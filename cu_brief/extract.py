"""Convert downloaded files to searchable text and record incomplete extraction."""

import io
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from bs4 import BeautifulSoup
from defusedxml import ElementTree as ET
from pypdf import PdfReader

from .common import HttpProblem, Problem, SessionExpired, clean, reason
from .file_io import max_bytes
from .library import original_path, save_original
from .progress import decoding, track
from .sync_modes import known, reuse_extraction

TEXT = {
    "txt",
    "md",
    "csv",
    "tsv",
    "json",
    "jsonl",
    "xml",
    "yaml",
    "yml",
    "rst",
    "tex",
    "py",
    "js",
    "ts",
    "css",
    "sql",
    "c",
    "cpp",
    "h",
    "java",
    "kt",
    "go",
    "rs",
    "ipynb",
    "log",
    "ics",
    "srt",
    "vtt",
    "rtf",
}
AUDIO = {
    "mp3",
    "mp4",
    "m4a",
    "mov",
    "mkv",
    "webm",
    "ogg",
    "oga",
    "opus",
    "wav",
    "aac",
    "flac",
    "avi",
    "mpeg",
}
IMAGE = {"png", "jpg", "jpeg", "webp", "tif", "tiff", "bmp", "gif"}
VIDEO = {"mp4", "mov", "mkv", "webm", "avi", "mpeg"}
VISUAL_GAP = "\nVisual track not indexed."
EARLIER_EMPTY_TEXT = (
    "source='handlog' AND kind='archived attachment' AND coverage='text' AND body=''"
)
SAVED_PARSE_COVERAGE = """coverage NOT IN ('text','directory')
    AND (coverage IN ('deferred','unparsed','original')
      OR (coverage='partial' AND kind IN ('attachment','linked attachment','archived attachment')
          AND lower(title) LIKE '%.pdf'))"""
EMPTY_TEXT = "File contained no extractable text"
# Avoid fetching large bodies just to check the outcome of an earlier image pass.
CACHED_EXTRACTION = (
    "coverage,state,CASE WHEN coverage='unparsed' THEN body END AS diagnostic"
)


def reuse_on_sync(previous, name, profile, *, legacy_native=False):
    """Reuse only version-matched rows. Explicit local reprocessing bypasses this."""
    coverage, state = previous["coverage"], previous["state"]
    if state.startswith("parse:") and state.split(":", 2)[1] in ("ocr", "all"):
        # Speech adds no new decoder to PDFs or still images. A completed OCR pass
        # can legitimately read no text on a logo. Missing tools and failed reads
        # have other diagnostics and must remain retryable.
        suffix = Path(name).suffix.lower().lstrip(".")
        if coverage == "partial" and suffix == "pdf":
            return True
        if (
            coverage == "unparsed"
            and previous["diagnostic"] == EMPTY_TEXT
            and (suffix in IMAGE or extraction_mime(state).startswith("image/"))
        ):
            return True
    return reuse_extraction(coverage, state, profile, legacy_native=legacy_native)


def deferred_media(name, mime, profile):
    ext = Path(name).suffix.lower().lstrip(".")
    mime = mime.lower()
    if profile in (None, "all") or ext == "svg" or mime.startswith("image/svg+xml"):
        return ""
    if profile != "all" and (ext in AUDIO or mime.startswith(("audio/", "video/"))):
        return "Speech transcription deferred."
    if profile == "text" and (ext in IMAGE or mime.startswith("image/")):
        return "Image OCR deferred."
    return ""


def is_video(ext, mime):
    return mime.lower().startswith("video/") or ext in VIDEO


def execute(cmd, data=None, timeout=180):
    run = subprocess.run(
        cmd,
        check=False,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
    )
    if run.returncode:
        raise Problem(f"{Path(cmd[0]).name} could not decode this file")
    return run.stdout.decode("utf-8", errors="replace").strip()


@decoding("ocr")
def ocr(data):
    if not shutil.which("tesseract"):
        raise Problem("Image OCR needs Tesseract and language data")
    return execute(
        ["tesseract", "stdin", "stdout", "-l", os.getenv("CU_OCR_LANG", "rus+eng")],
        data,
    )


@decoding("speech")
def transcribe(data, ext):
    model = os.getenv("CU_WHISPER_MODEL")
    if not model:
        packaged = (
            Path(__file__).resolve().parents[1]
            / ".file-readers/share/cu-brief/whisper-base.bin"
        )
        if packaged.is_file():
            model = str(packaged)
    if not model or not shutil.which("whisper-cli") or not shutil.which("ffmpeg"):
        raise Problem("Transcription needs ffmpeg, whisper-cli and CU_WHISPER_MODEL")
    with tempfile.TemporaryDirectory() as folder:
        src, wav, out = (
            Path(folder) / f"media.{ext}",
            Path(folder) / "audio.wav",
            Path(folder) / "out",
        )
        src.write_bytes(data)
        execute(
            [
                "ffmpeg",
                "-nostdin",
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                str(src),
                "-vn",
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(wav),
            ]
        )
        execute(
            [
                "whisper-cli",
                "-m",
                model,
                "-f",
                str(wav),
                "-l",
                "auto",
                "-otxt",
                "-of",
                str(out),
            ],
            timeout=7200,
        )
        return out.with_suffix(".txt").read_text()


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def xml_blocks(data):
    root = ET.fromstring(data)
    blocks = []
    for el in root.iter():
        if local_name(el.tag) in {"p", "row", "h"}:
            text = "".join(el.itertext()).strip()
            if text:
                blocks.append(text)
    return "\n".join(blocks) or " ".join(root.itertext()).strip()


def office(z, ext):
    names = z.namelist()
    if ext == "xlsx":
        strings = []
        if "xl/sharedStrings.xml" in names:
            strings = [
                "".join(el.itertext())
                for el in ET.fromstring(z.read("xl/sharedStrings.xml"))
            ]
        output = []
        for path in names:
            if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", path):
                output.append(path)
                for cell in ET.fromstring(z.read(path)).iter():
                    if local_name(cell.tag) == "c":
                        value = "".join(cell.itertext())
                        if cell.get("t") == "s" and value.isdigit():
                            value = strings[int(value)]
                        output.append(f"{cell.get('r', '')} {value}")
        return "\n".join(output)
    if ext in {"odt", "ods", "odp"}:
        paths = ["content.xml"]
    elif ext == "docx":
        paths = [
            p
            for p in names
            if re.fullmatch(
                r"word/(document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml",
                p,
            )
        ]
    else:
        paths = [
            p
            for p in names
            if re.fullmatch(r"ppt/(slides/slide|notesSlides/notesSlide)\d+\.xml", p)
        ]
    return "\n".join(xml_blocks(z.read(path)) for path in paths)


def extract(name, data, mime="", depth=0, *, profile=None):
    ext = Path(name).suffix.lower().lstrip(".")
    mode = mime.split(";")[0].lower()
    if not ext:
        ext = (mimetypes.guess_extension(mode) or "").lstrip(".")
    deferred = deferred_media(name, mime, profile)
    if deferred:
        return deferred, "deferred"
    if ext == "svg" or mode == "image/svg+xml":
        root = ET.fromstring(data)
        text = "\n".join(
            "".join(element.itertext()).strip()
            for element in root.iter()
            if local_name(element.tag) in {"text", "title", "desc"}
        ).strip()
        if text:
            return text, "text"
        if profile == "text":
            return "Image OCR deferred.", "deferred"
        return ocr(data), "text"
    if ext == "pdf" or data.startswith(b"%PDF"):
        pages, missing = [], []
        for i, page in enumerate(PdfReader(io.BytesIO(data)).pages, 1):
            try:
                content = (page.extract_text() or "").strip()
            except Exception:  # noqa: BLE001 - isolate malformed PDF pages before OCR
                content = ""
            if not content:
                if (
                    profile != "text"
                    and shutil.which("pdftoppm")
                    and shutil.which("tesseract")
                ):
                    try:
                        with tempfile.TemporaryDirectory() as folder:
                            prefix = str(Path(folder) / "page")
                            execute(
                                [
                                    "pdftoppm",
                                    "-f",
                                    str(i),
                                    "-l",
                                    str(i),
                                    "-r",
                                    "150",
                                    "-singlefile",
                                    "-png",
                                    "-",
                                    prefix,
                                ],
                                data,
                            )
                            content = ocr(Path(prefix + ".png").read_bytes())
                    except (Problem, OSError, subprocess.SubprocessError):
                        content = ""
                if not content:
                    missing.append(str(i))
            pages.append(content)
        if not any(pages) and profile != "text":
            raise Problem("PDF contains no extractable text")
        return "\n".join(pages) + (
            "\nPages with no readable text: " + ", ".join(missing) if missing else ""
        ), ("deferred" if profile == "text" else "partial") if missing else "text"
    if ext in {"docx", "pptx", "xlsx", "odt", "ods", "odp", "zip"}:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(item.file_size for item in z.infolist()) > max_bytes() or depth > 2:
                raise Problem("Archive exceeds extraction limit")

            def member_text(member):
                skipped = deferred_media(member.filename, "", profile)
                if skipped:
                    return skipped, "deferred"
                try:
                    return extract(
                        member.filename,
                        z.read(member),
                        depth=depth + 1,
                        profile=profile,
                    )
                except Exception as exc:  # noqa: BLE001 - keep readable members of a damaged archive
                    return reason(exc), "partial"

            if ext != "zip":
                text = office(z, ext)
                result = "text"
                for member in z.infolist():
                    if member.is_dir() or not re.search(
                        r"/media/|/embeddings/|^Pictures/", member.filename
                    ):
                        continue
                    body, status = member_text(member)
                    text += "\n" + member.filename + "\n" + body
                    if status != "text" and result != "deferred":
                        result = status
                return text, result
            parts, result = [], "text"
            for item in z.infolist():
                if item.is_dir():
                    continue
                body, status = member_text(item)
                parts.append(item.filename + "\n" + body)
                if status != "text" and result != "deferred":
                    result = status
            return "\n".join(parts), result
    if ext in {"html", "htm"} or mode == "text/html":
        return BeautifulSoup(data, "html.parser").get_text("\n", strip=True), "text"
    if ext in TEXT or mode.startswith("text/"):
        for encoding in (
            "utf-8-sig",
            "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "cp1251",
        ):
            try:
                return data.decode(encoding), "text"
            except UnicodeError:
                continue
        raise Problem("Unknown text encoding")
    if ext in IMAGE or mode.startswith("image/"):
        return ocr(data), "text"
    if ext in AUDIO or mode.startswith(("audio/", "video/")):
        body = transcribe(data, ext)
        if body.strip() and is_video(ext, mode):
            return body + VISUAL_GAP, "partial"
        return body, "text"
    if profile and data and not re.search(rb"[\x00-\x08\x0e-\x1f\x7f]", data):
        try:
            return data.decode("utf-8-sig"), "text"
        except UnicodeDecodeError:
            pass
    raise Problem("No text decoder for this file type")


def extract_attachment(name, data, mime="", *, profile=None):
    body, status = extract(name, data, mime, profile=profile)
    if not body.strip():
        raise Problem(EMPTY_TEXT)
    return body, status


def native_text(name, data, profile=None):
    """Use the selected decoders, or the original handbook reader for legacy calls."""
    ext = Path(name).suffix.lower()
    try:
        if profile:
            return extract_attachment(name, data, profile=profile)
        if data.startswith(b"%PDF-"):
            pages = [
                (page.extract_text() or "").strip()
                for page in PdfReader(io.BytesIO(data)).pages
            ]
            if any(pages):
                return "\n".join(pages), "text" if all(pages) else "partial"
        elif ext in {".docx", ".xlsx"}:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if sum(member.file_size for member in archive.infolist()) > max_bytes():
                    raise Problem("Archive exceeds extraction limit")
                body = office(archive, ext[1:])
                if body.strip():
                    has_media = any(
                        "/media/" in member.filename
                        or "/embeddings/" in member.filename
                        for member in archive.infolist()
                    )
                    return body, "partial" if has_media else "text"
    except Exception as exc:  # noqa: BLE001 - legacy decoder boundary
        return reason(exc), "unparsed"
    return "", "original"


def extraction_bytes(path):
    if path.stat().st_size > max_bytes():
        raise Problem("Original saved; text extraction exceeds CU_FILE_MIB")
    return path.read_bytes()


def extract_original(name, path, mime, *, profile=None):
    return extract_attachment(name, extraction_bytes(path), mime, profile=profile)


def saved_video_transcript(scan, scope, key, version):
    row = scan.db.execute(
        """SELECT body FROM records WHERE source=? AND scope=? AND key=? AND version=?
           AND kind='attachment' AND coverage='partial'""",
        (scan.source, str(scope), str(key), str(version)),
    ).fetchone()
    if row and row[0].endswith(VISUAL_GAP) and row[0][: -len(VISUAL_GAP)].strip():
        return row[0]
    return None


def attachment(
    scan,
    scope,
    key,
    version,
    name,
    url,
    loader,
    *,
    channel="",
    parent="",
    mime="",
    raise_http=(),
    reuse=None,
):
    content = getattr(scan, "content", None)
    if known(scan, scope, key):
        return
    cached = scan.cached(scope, key, version)
    if not cached and content and not getattr(scan, "new_only", False):
        prior = scan.db.execute(
            f"SELECT id,{CACHED_EXTRACTION} FROM records WHERE source=? AND scope=? AND key=? AND version=?",
            (scan.source, scope, key, str(version)),
        ).fetchone()
        if prior and reuse_on_sync(prior, name, content, legacy_native=True):
            scan.retain(scope, prior["id"])
            cached = True
    path = original_path(scan.archive, scan.source, scope, key, version)
    transcript = (
        saved_video_transcript(scan, scope, key, version)
        if not cached
        and version
        and is_video(Path(name).suffix.lower().lstrip("."), mime)
        else None
    )
    file_issue = f"{scope}/file/{key}"
    shared = None
    state = extraction_state(content, mime)
    try:
        if not path and reuse:
            path, shared = reuse()
        if not path:
            path = save_original(
                scan.archive,
                scan.source,
                scope,
                key,
                version,
                name,
                loader(),
                channel=channel,
            )
    except SessionExpired:
        raise
    except Exception as exc:
        if isinstance(exc, HttpProblem) and exc.status in raise_http:
            raise
        body, status = reason(exc), "unavailable"
        scan.issue(file_issue, body)
        if cached or transcript is not None:
            return
    else:
        scan.db.execute(
            "DELETE FROM issues WHERE source=? AND scope=?", (scan.source, file_issue)
        )
        if cached:
            return
        if transcript is not None:
            body, status = transcript, "partial"
        elif (
            shared is not None
            and Path(name).suffix.lower() == Path(shared["title"]).suffix.lower()
            and reuse_on_sync(shared, name, content, legacy_native=True)
        ):
            body, status, state = shared["body"], shared["coverage"], shared["state"]
        else:
            try:
                skipped = deferred_media(name, mime, content or "all")
                if skipped:
                    body, status = skipped, "deferred"
                else:
                    body, status = extract_original(name, path, mime, profile=content)
            except Exception as exc:  # noqa: BLE001 - retain the original on decoder failure
                body, status = reason(exc), "unparsed"
    scan.put(
        scope,
        key,
        "attachment",
        name,
        body,
        url,
        channel=channel,
        parent=parent,
        coverage=status,
        version=version,
        state=state,
    )


def extraction_state(content, mime):
    if not content and not mime:
        return ""
    content = content or "all"
    # Keep the decoder hint for saved originals with names such as "inline-3".
    mime = mime.partition(";")[0].strip().lower()
    suffix = ":" + mime if re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", mime) else ""
    return "parse:" + content + suffix


def extraction_mime(state):
    parts = state.split(":", 2)
    return parts[2] if len(parts) == 3 and parts[0] == "parse" else ""


def parse_deferred(archive, source, profile, on_record):
    """Retry deferred or failed extraction from originals already saved locally."""
    from .archive import VISIBLE_RECORD
    from .archive_schema import EMPTY_ATTACHMENT_TEXT

    # Earlier archives have a partial index for empty *current* files.
    # Keep it usable and find any retained blank copies by their own kind.
    ids = archive.db.execute(
        f"""SELECT id FROM records r WHERE source=? AND {VISIBLE_RECORD}
           AND {SAVED_PARSE_COVERAGE}
           UNION ALL SELECT id FROM records r INDEXED BY by_empty_attachment_text
           WHERE source=? AND {VISIBLE_RECORD}
           AND {EMPTY_ATTACHMENT_TEXT}
           UNION ALL SELECT id FROM records r WHERE source=? AND {EARLIER_EMPTY_TEXT} ORDER BY id""",
        (source, source, source),
    ).fetchall()
    complete = True
    for (rid,) in track("files", ids):
        row = archive.db.execute(
            f"""SELECT scope,key,title,version,state,coverage FROM records WHERE id=?
                AND (({SAVED_PARSE_COVERAGE}) OR ({EMPTY_ATTACHMENT_TEXT}) OR ({EARLIER_EMPTY_TEXT}))""",
            (rid,),
        ).fetchone()
        if not row:
            continue
        if row["coverage"] == "partial":
            if profile == "text":
                continue
        elif row["coverage"] != "text" and reuse_extraction(
            row["coverage"], row["state"], profile
        ):
            continue
        mime = extraction_mime(row["state"])
        if deferred_media(row["title"], mime, profile):
            continue
        try:
            path = original_path(
                archive, source, row["scope"], row["key"], row["version"]
            )
            if path is None:
                # A failed download needs a file retry before it is eligible here.
                if row["coverage"] in ("deferred", "text", "partial"):
                    complete = False
                continue
            on_record()
            body, status = extract_original(row["title"], path, mime, profile=profile)
            if row["coverage"] == "partial" and status != "text":
                complete = False
                continue
        except Exception as exc:  # noqa: BLE001 - isolate decoder failures per saved file
            complete = False
            if row["coverage"] in ("deferred", "partial"):
                # Limited decoders may already have indexed entire pages of text.
                # Keep their text and profile available for the next upgrade attempt.
                continue
            body, status = reason(exc), "unparsed"
        archive.db.execute(
            """UPDATE records SET body=?,coverage=?,state=? WHERE id=? AND version=?
               AND state=? AND coverage=? AND (coverage!='text' OR body='')""",
            (
                clean(body),
                status,
                extraction_state(profile, mime),
                rid,
                row["version"],
                row["state"],
                row["coverage"],
            ),
        )
    return complete
