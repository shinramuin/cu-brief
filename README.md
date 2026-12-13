# CU Brief

CU Brief is an independent desktop app for Central University students. The dashboard shows deadlines, assessments, and the calendar. Open an entry to read its instructions, review lesson materials, or open saved originals. A local Python reader imports LMS, Time, and Yandex Mail and Calendar into SQLite. The Rust desktop interface supports Russian and English.

## Install from a release

Download the package for your computer from [Releases](https://github.com/shinramuin/cu-brief/releases). Extract it into a writable folder in your home directory. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) first. The launcher uses the lockfile to install a private Python environment on first use. This requires internet access. You can reopen it offline to read your archive.

| System | Download | Start |
| --- | --- | --- |
| Debian, Ubuntu, Fedora or Arch Linux, x86-64 | `cu-brief-linux-x86_64.tar.gz` | Run `./cu-brief` in the extracted folder |
| NixOS, x86-64 | `cu-brief-linux-x86_64.tar.gz` | Run `nix-shell nixos.nix --run ./cu-brief` in the extracted folder |
| Windows 10/11, x64, NTFS volume | `cu-brief-windows-x86_64.zip` | Extract all files, then open `CU Brief.cmd` |
| macOS 15+ on Apple Silicon | `cu-brief-macos-arm64.tar.gz` | Open `CU Brief.command` in Terminal |
| macOS 15+ on Intel | `cu-brief-macos-x86_64.tar.gz` | Open `CU Brief.command` in Terminal |

The desktop binaries are unsigned. The Linux build uses glibc 2.35 or later and requires a graphical desktop with X11 or Wayland, an OpenGL/Vulkan or software graphics stack, and an unlocked Secret Service keyring. Windows uses Windows Credential Manager. macOS uses your login Keychain. Automatic system appearance monitoring and the extended accessibility adapter currently target GNOME/Linux.

On **Intel macOS**, the pinned cryptography dependency builds from source on first launch. Install the Xcode Command Line Tools, Rust, and OpenSSL 3 beforehand. With Homebrew, use `brew install rust openssl@3`. [Dependency build instructions](https://cryptography.io/en/latest/installation/).

### NixOS

The binary archive includes a Nix shell with the native dynamic loader, Python and Chromium. Start it with the command in the table above. For a source build, use a graphical session with an unlocked Secret Service keyring and a configured nixpkgs channel. From the source checkout run:

```sh
nix-shell --run 'uv sync --frozen && apps/desktop/launch'
```

The shell uses the Nix Python and Chromium. The first launch compiles the desktop using Cargo. Later launches reuse the optimized build. This works from the source checkout as well. Optional local OCR and speech readers are described in `infra/readers.nix`.

When running the CLI directly on NixOS, make sure native Node.js and Chromium are on your path. CU Brief prefers the native Node executable on NixOS. An explicit `PLAYWRIGHT_NODEJS_PATH` takes precedence. The supplied Nix shells set both executable paths.

## Connect your own account

1. Choose **Sign in with CU** on the first screen or start CU sign-in in **Sources**. Complete the university's sign-in and 2FA in the browser. The app checks each connected service. A service may request a new session when it expires.
2. Select the import scope and the content you want, then refresh. You can read text, retain originals, and request a full history or a new-entries scan.
3. Open **My day** or **Assessments**. Select an entry to see its details and the available files.

The first launch separates CU sign-in from downloading. Complete sign-in in the browser, then choose **Import data**. **Deadlines and calendar** loads a smaller preview when LMS and Yandex Calendar are connected. If only LMS is available, choose **LMS deadlines only**. You can choose other import modes in **Sources** and import materials later. CU Brief stores the archive locally. If an existing archive is locked, unreadable or damaged, **Read archive again** only retries the local read. It never replaces your data or starts a remote import.

CU Brief checks saved sessions in parallel. Each service shows its own result. Missing or expired sessions share one browser. After a successful check of all four services, the desktop reuses those results. A single-service or incomplete sign-in triggers a separate access check. You can request a new check at any time after sign-in. A service outage leaves the other connections available. If you close a pending sign-in tab, start **CU sign-in** again to continue with the remaining services. For command-line status events, use `cu-brief connect account --progress-json`. The events contain service names and status codes only.

A damaged saved session prompts for sign-in on the affected service. A locked keyring has a separate warning. Access checks leave the saved entries untouched. A quick refresh can reuse an access check from the last two minutes when the connected services match and the account readers finished or were busy. The displayed access date and time stay unchanged. Choose **Check access** for a fresh test. To reconnect, choose **Sign in**. Windows and macOS limit each saved session to 1,024,000 characters of serialized ASCII JSON. CU Brief publishes a replacement only after writing every piece. If the previous manifest is unreadable, unidentified pieces can remain in the system keyring.

Sign-in uses an installed Chrome, Chromium, or Windows Edge. Set `CU_CHROME` to an executable path to choose a browser. Alternatively, in the extracted package, run `uv run --frozen playwright install chromium`. Outside NixOS the app uses the Playwright Node runtime by default and falls back to a local Node.js installation. Telegram needs separate setup. Enable Handlog only if you have permission to mirror its content.

Time automatically syncs the active public and private channels you belong to and all accessible direct messages and group chats, including muted chats and chats hidden from the sidebar. Channel changes take effect on refresh. Earlier records from excluded channels stay on disk and are omitted from ordinary searches.

## Following your day

**My day** keeps the next timed deadline and its remaining time together. The clock moves expired tasks into the overdue list and updates current events while the window is open. It uses the selected timezone and reads only local data. Date-only deadlines stay open through that day. The agenda preserves separate end times for simultaneous events and shows the original date of an overnight session. A stale LMS or calendar snapshot carries a warning even when its list is empty.

In **My day → Calendar**, **Choose date** browses today and the next 90 days without changing the deadline list. Dots show saved events. Select any day, including one with no dots, and use the arrows to move a day at a time. **Today and tomorrow** restores the default view. **Esc** first closes the date picker, then restores the two-day view. Opening a class and returning keeps your selected day. A date without events only describes this local archive. Calendar access and the time of the last successful refresh still matter.

### Reading a date from the terminal or an agent

Use `cu-brief agenda` or the read-only MCP tool `study_agenda` for today and tomorrow. For example, `cu-brief agenda --start 2026-12-14 --days 7 --view assessments` shows possible assessments in that week. In MCP the date parameter is `start_date`. Choose `all`, `events`, `deadlines` or `assessments`, request 1–91 days and pass `next_offset` as `offset` for the next page. Dates use the desktop timezone by default, with Europe/Moscow as the fallback.

The agenda includes past events on the requested dates and open work, with links and archive IDs. `overdue_total` and `undated_total` cover all open work, including items outside those dates. Check `sources` for the last successful import, the separate LMS deadline check and any stale data. Assessment matches use title keywords. Verify them in the linked records. A room inferred from a title is labeled `location_from: title`. This reader never starts a sync.

### Checking your day

For a quick update choose **Deadlines and calendar** next to **Details** in **My day** or run `cu-brief check-day`. The shortcut appears once access to LMS and Yandex Calendar is confirmed, including a separately configured calendar feed. This always contacts the two services, even when your usual import is set to local files. It checks LMS tasks, then refreshes current calendar data using the incremental reader. No course scan, mailbox, chat history or handbook is involved. Calendar files embedded in the feed use the text profile.

The two results are independent. If LMS is busy or needs sign-in, Calendar can still update. Only Calendar gets a new successful import timestamp. Use **Refresh all** to run the usual import with your saved settings. For machine-readable per-service progress, use `cu-brief check-day --progress-json`.

### Reading refresh times

**Sources** shows the current step, elapsed time for the whole refresh and the time spent on each active source. Queue time counts toward the total. After the run, the summary also shows the longest step when two or more sources were timed and one took visibly longer. Times under a second and skipped sources have no duration label.

After reopening CU Brief, a duration appears only if the archive has matching start and finish times for the latest successful run. A partial or stopped run keeps its previous last-success timestamp.

### Stopping a long refresh

Choose **Stop** next to import progress in **My day** or **Sources**. This control appears after the first second when the bundled reader is ready. It applies only to the import started in this window. A request, file conversion or other step already in progress may take time to finish. You can browse the archive while waiting.

After an upgrade, **Local archive indexes** shows completed steps out of the steps needed on this device. These local steps don't count as checked sources or change the last successful import time. You can stop here too. The next refresh resumes with the missing indexes. If another process is writing to the archive, **Waiting for archive access** means CU Brief is waiting for its turn. Stop cancels only this refresh.

A stopped refresh keeps records already saved and the last successful update time for the unfinished source. Completed sources keep their new results. To resume, run the same refresh again. Full history rechecks earlier entries. Closing a window does not send a stop request.

### Checking LMS deadlines quickly

Choose **Check LMS dates** in **My day** or run `cu-brief check-deadlines`. The app reads the student task list and personal deadlines in parallel. If existing assignments changed, a second counter tracks those details. These reads use up to two sessions, and a date check saves its results together after both reads finish. It skips course pages, comments and file downloads. New tasks appear as previews. Open a preview to load the individual assignment, or refresh LMS in **Sources** for all the materials. **New entries only** can complete these previews. It also flags changes to previous assignments for a separate date check, keeping the original import selection intact.

The check shares the LMS import lock and commits its updates together. A failed check keeps the previous schedule. Open assignments missing from the feeds are flagged and retained until a full import can confirm removal. The deadline check has its own timestamp and never advances the last successful LMS import.

### Loading one assignment

Open a saved LMS assignment and choose **Load from LMS** or **Refresh assignment**. The app reads that personal task, matches its exact exercise, checks its comments and downloads their attachments using your current content setting. The button contacts LMS even if your regular refresh is set to local file processing. An interrupted download can be retried. Other lessons, earlier comments and the full source status stay in place. The equivalent CLI command is `cu-brief refresh-assignment 123 --content text`, where 123 is the local archive ID. The MCP read tools use saved data only.

When a task and exercise reference the same LMS file path and version, CU Brief verifies the saved original against its SHA-256 digest and shares the bytes. Both records retain their own links and IDs. A matching extraction can be reused. A different file type, a stronger requested profile or a previous decoder error can still trigger local parsing.

## Planning assessments

Assessments combines upcoming calendar sessions with open LMS deadlines whose original titles suggest an exam, assessment, defence, project or similar work. It uses English and Russian keywords, so check the source for official requirements. Calendar appointments and LMS submission times remain separate even when they coincide. Past-due open work has its own disclosure in the unfiltered list.

Choose a source, day or month to narrow the list. The source totals reflect the chosen period and the calendar dots reflect the chosen source. Choose **All dates** to clear the period. On narrow screens use **Choose date** to reveal the picker. Settings → Date and time controls the display timezone, hour format and first weekday. All-day dates stay on their original day.

### Checking course scores

Open **Assessments → Course scores** to read your saved LMS results. The list is local. **Refresh scores** and **Check LMS dates** contact LMS independently. It lists courses from the saved LMS course directory. A course listed only in older assignments may still appear in Archive.

- **Upcoming** and **Overdue** count courses with dated, unfinished LMS work. Each course can appear in both filters. The first sorts by next deadline, the second by the most recently missed one. Open a course from either filter to go straight to its assignments. From **All** or **With blockers**, expand **LMS deadlines**. These lists use all open deadlines, including those hidden on My day. Assignments without a matching course ID are counted separately.
- **With blockers** filters by explicit LMS flags. A missing score stays unknown and a recorded zero stays visible. CU Brief does not predict whether you will pass or qualify for a retake.
- Choose a course for its activity weights, individual scores, blocker details and any linked syllabus. Open an activity to see the raw points on the assignment’s own scale. LMS can also supply a normalized score. The course total comes from LMS. A syllabus minimum appears only when the linked document contains a recognized rule.
- **Refresh scores** checks the student overview and each matching course’s performance and activity rules. Each pair is saved together. A failed pair keeps earlier results and is flagged. If course enrollment changed, run an LMS import in **Sources**. A score check uses the LMS writer lock and leaves assignments, files and overall LMS freshness alone.
- **New entries only** skips existing results. **Check LMS dates** checks individual task metadata. The score timestamp tracks the actual score check, which can differ from either of those updates. Older archives may lack this timestamp.
- **Esc** returns from an assignment to the same activity, from a course to the list and from the list to the assessment planner. Leaving Assessments closes the score view.

The local commands are `cu-brief scores`, `cu-brief scores --course ID` and `cu-brief check-scores --progress-json`. A connected assistant can read saved results through `course_standing`. It cannot start a refresh through that tool.

For a local comparison, run `cu-brief scores --with-work` or call `course_standing(include_work=true)`. Each course gets an `open_work` section with upcoming, overdue and undated counts, record IDs and links. Unmatched assignments and the last deadline check appear under `work_status`. The overview shows one example per group. Choose `--course ID` or `course_id` for ten per group. Continue with `--work-offset` or `work_offset` using the returned `next_offset` in the same view. Dates follow the desktop setting unless you pass a display zone.

## Searching the desktop archive

Switch tabs with **Ctrl+1** through **Ctrl+5** in order of appearance (My day, Assessments, Archive, Sources, Settings). **Ctrl+,** also opens Settings. Use **Command** instead of **Ctrl** on macOS. In the compact menu, **Esc** returns to the previous scroll position.

Open **Archive** with **Ctrl+K** or **Command+K** on macOS. Press the shortcut again to focus the current search. An empty query shows the most recently added local records. Type word prefixes in any order, such as `статист недел`, or enter an archive number such as `#123`. All words must match. A record number is local to your archive. Press **Enter** after a number to open the matching entry directly. Current filters and Time access still apply.

Press **↓** in the search field to jump directly to the first result, even if the search is still running. **↑** and **↓** move through the current page. **Enter** opens the selected item. **Esc** returns to the same row. Press **↑** from the first row to edit your search again. The same arrows work in the Time conversation list. Use **Tab** to visit filters and page controls.

On narrow screens or at high zoom, open **Filters** to choose a source, search files or use exact phrases. **Esc** hides the controls. Active filters stay visible above the results. **Clear filters** keeps the search text.

Choose **Copy #123** on an entry or document to copy its local reference. An open attachment has its own number. Paste the reference into Archive, ask the connected agent to look up that number with `search_archive`, or run `cu-brief search '#123'` (quote the number in a shell). Only the reference goes on the clipboard. Bare digits search text. The same number can point to different records on different machines.

New desktop searches match standalone numbers in full. `кей 3` finds both `Кейс №3` and `3 новый кейс`. Toggle **Whole numbers** off to include `Кейс 30` as well. A code such as `105S` still matches `105S1`. Clearing the search text restores whole numbers for the next search. In the CLI, add `--whole-numbers` to `search`, `browse-lms` or `browse-time --chat-record …` for the same behavior. The corresponding agent tools accept `whole_numbers=true`. These tools continue to use prefixes for digits by default.

Word searches start with the most relevant matches. Choose **Recently added first** to see the last records imported into this archive, including older messages from a history import. On small screens the option is under **Filters**. Clear the query to restore relevance. Use **Changes** to find edits to existing records.

For the same order, use `--added-first` with `search`, `browse-lms` or `browse-time --chat-record …`. The corresponding agent tools accept `added_first=true`. The order uses local record numbers. An edit keeps its original number.

Turn on **Exact phrase** to match consecutive whole words within a single title, file text, author or channel. For example, `Week 13` matches `Week_13` and skips `Week 130` and `13 weeks`. Case and punctuation are ignored. Turn the option off to return to word prefixes. Record numbers still open the same entries.

Use `cu-brief search --phrase "Кейс 3"` in the terminal. The same option is available in `browse-lms` and in `browse-time` with `--chat-record`. The corresponding read-only MCP tools `search_archive`, `browse_lms` and `browse_time` accept `phrase=true`. A phrase can contain up to 32 words and 320 characters.

- Choose a source and turn on **Files only** to find attachments by name or extracted text. Results respect current Time membership. The search runs locally and keeps its query in memory while the app is open.
- Open a result to see its content, instructions, links or saved files. **Open match** brings the highlighted line into view in the local text reader. For longer documents a one-term or exact-phrase search can show the first matching passage. Multi-word searches continue to favor nearby matches. These are text chunks, so their numbers can differ from the printed page numbers in a PDF.
- On an attachment, choose **Attached to** to open its saved email, assignment, comment or article. **Back to file** restores the file and search context. Time files use the discussion view.
- **Esc** returns to the previous view. To start in the archive, choose **Settings → My day → Start page → Archive** and save.
- Scans, handwriting and recordings are searchable only when extraction has recovered text. Use **Sources → Deferred files** with the appropriate content mode to process saved originals on this device.

### Find a document by name or format

In **Archive**, choose **Files only** and open **All formats**. Select PDF, documents, slides, tables, code and notebooks, archives, images, audio and video, or calendars. CU Brief checks the final filename extension. A file named `worksheet.pdf.zip` appears under archives. Leave the search empty to browse, or use **File names only** to ignore matches inside a file. Names are searchable even when the file has no extracted text. The next local import builds a separate filename index for faster prefix searches. This indexes the saved names once without downloading files. Older archives stay searchable until then.

If a search comes up empty, **Search all files** keeps your words, source, course or chat and removes the format and name restrictions. Turning off **Files only** also clears those restrictions. These filters only change which records you see.

For example, run `cu-brief search --file-type pdf --name-only --whole-numbers "Week 13"` to skip Week 130 and documents that mention Week 13 only in the body. The same filters work with `browse-lms` and with `browse-time --chat-record ID`. The MCP tools `search_archive`, `browse_lms` and `browse_time` accept `name_only` and `file_type`. Choose `all`, `pdf`, `documents`, `slides`, `tables`, `code`, `archives`, `images`, `media` or `calendars`.

### Reviewing recent requests

Open **Archive → Requests & deadlines** to check the last 24 hours, 3, 7 or 14 days. The source buttons show separate match counts for Time, Yandex Mail, LMS comments and Telegram when available. Choose a message to open the full entry and its saved context. Escape goes back one step. Leaving this view restores the previous search and page.

CU Brief checks the title and first 1,600 saved characters for Russian and English phrases and highlights the wording it found. It skips records marked as your own, closed records and Time conversations marked as left. Check the original and the source warnings before acting. Group announcements may concern other students and a message without a matching phrase can be missed. No task is created.

For offline access, use `cu-brief review-messages --hours 72 --source time` or MCP `review_messages(hours=72, source="time")`. Valid sources are `all`, `time`, `mail`, `lms` and `telegram`. The time window accepts 1–336 elapsed hours. Use `next_offset` for another page of up to 50 results and `read_record` for full text. Times and counts are recalculated at each request.

### What changed after a refresh?

Open **Archive → Changes** or **Sources → Changes in the last 24 hours**. Choose 24 hours, 7 days or 30 days. Combine the period with a source, course, file filter, search words or a record number. Turn off **Changes** to return to regular search.

The list shows each record once, sorted by the latest time this device saved an addition or detected an edit. Deadlines and event times in the original records remain unchanged. A backfilled document can appear today even if it was published months ago. The change label highlights a changed date or status when applicable. Edits to extracted text also count. Checking the same content again leaves its timestamp alone.

Tracking starts when this reader first prepares the archive for writing. Existing records appear only after a tracked change. The archive keeps one marker per content record and removes it when that record is deleted. This view omits account metadata, channel listings and raw calendar feeds. Check **Sources** for coverage, especially after an incomplete import. **New entries only** can miss edits to older entries.

For terminal queries use `cu-brief changes --hours 24 --source lms`. The read-only MCP tool `recent_changes` also accepts `hours` (1–720), `source`, `offset` and `limit` (1–50). Follow `next_offset` for more. A null `tracking_started_at` means tracking has yet to start.

### What goes with an assignment?

Open an LMS task to see its instructions, file groups and saved submission evidence. Exercise handouts, your response, comment attachments and unclassified files have separate headings. A submission requires evidence such as a recorded submission time or an uploaded response. A score by itself is insufficient. A missing file warning means LMS listed an upload without a corresponding local file record. CU Brief still uses your personal deadline when the exercise lists a different one.

A course handout can appear on both the exercise and the task. CU Brief matches its LMS file path and version to combine the extracted text and saved original. Two PDFs with the same display name can serve different purposes. Use **More** on a saved file to open the other available actions.

Use `cu-brief checklist ID` with a local assignment number or ask an agent to call `submission_checklist`. Both report instructions, references, uploads, feedback files, deadline sources and lesson previews. The preview includes up to six lessons, four notes and eight files per lesson. The current lesson appears first. Materials elsewhere in the topic are context for study. They do not automatically add submission requirements. Use `read_record` for the text at a returned ID or `browse_lms` to explore further.

### Browsing LMS courses

In **Archive**, choose **Courses** to see courses and the number of saved assignments and file entries in each. Choose a course, then **Topics** and **Lessons** to narrow the results. A course can appear without an outline when the archive has personal assignments but no current course listing. The same document can be attached in several places. Each file entry counts separately.

**Assignments** and **Files only** work with text and record number searches. Choosing another source clears the course filter. **Esc** in the picker returns to the previous search. The outline uses local LMS IDs and works offline.

Open a lesson record for its own notes and handouts. Use **Browse lesson records** in an assignment, comment or file to see the rest of that lesson. If the archive only has the parent course, the link opens the course instead.

From a terminal, start with `cu-brief browse-lms`. Use the IDs it returns with `--course`, `--topic` and `--lesson`. Add `--view files`, `--view materials` or `--view assignments` to skip straight to those records. The equivalent read-only MCP tool is `browse_lms`. Both accept a text query and return the next offset for paged results. Use the local record ID with `read_record` or `cu-brief read` to read the full text.

The desktop app starts one local reader when you open details, course scores, a Time thread or Requests & deadlines. The app talks to it through private standard input and output. It closes the archive after each request and exits after a minute of inactivity. Imports and sign-in use their usual commands independently. Older CLI builds can still open individual entries.

### Reading a saved document

Choose **Read text** to open an extracted file or saved record. Where available, **Text** shows just the message or lesson text. **Original record** includes the other saved fields.

- **Ctrl+F** or **⌘F** finds a literal phrase in the current view across the whole record, including page breaks. It ignores case in Russian and English. Type up to 160 characters and press **Enter**. Press **Enter** again for the next match or choose **Previous** to go back. When you see a preview, **Show in text** jumps to that line. Use the find shortcut again to return to the search field.
- Click the page number or press **Ctrl+G** or **⌘G** to jump to a page. Each text page holds up to 3,500 characters. These numbers can differ from the original PDF pagination. **Copy page** copies only the displayed page.
- **Esc** closes the current control, then returns to the entry.

### Reading email and invitations

**Archive → Yandex Mail** shows the letter first. **Record details → Archived record** keeps the saved message headers and calendar text available. A preview label means only the beginning of the message was archived.

An invitation or cancellation shows the dates that arrived in the email. Expand **Message text** to read the letter. The panel shows up to four events per notice. It does not expand recurring meetings, change your calendar or send a response. Check the latest calendar for later changes. If a calendar payload is malformed or the email exceeds 256 Ki characters, use the saved text or open the source.

### Finding a Time conversation

Open **Archive → Time → Conversations**. Search by name, or choose **Direct**, **Groups** or **Channels**. The list sorts by the last saved message and shows local message counts. The number beside each name distinguishes conversations with identical labels. **Enter** opens the first match. **Esc** returns to the previous search.

Select a conversation to see its messages, newest first. Existing search text, **Files only** and **Changes** stay active. Choose **Show all messages** to remove those filters within the conversation. From an individual Time result, **Open conversation** takes you to its message history. The directory uses only saved records. It can include empty channels and individually imported threads. It omits conversations marked as left.

The local command `cu-brief browse-time --category groups` and the read-only MCP tool `browse_time(category="groups")` list saved conversations. Pass the returned ID to `cu-brief browse-time --chat-record 123` or `browse_time(chat_record=123)`. An ID from a message or attachment in that conversation also works. Use `query` to search within it and `files_only=True` to find documents. Pass `next_offset` as `offset` for subsequent pages.

### Reading a Time discussion

Open a message, reply or file in **Archive** to see its local discussion. The first page contains the selected reply, with the original post above the replies when it was archived. Use **Earlier** and **Later** to move through a long thread. Expand a post for the full record, other attachments and the link back to Time. **Esc** returns from the text reader, then closes the expanded post, then returns to search. An incomplete thread is marked when the root or a known part of the import is missing.

Choose **Nearby messages** for the surrounding conversation. CU Brief centers the seven-message view on the selected post or the message that carried the file. **Earlier** and **Later** move through saved, dated messages and replies from the same chat in chronological order. Replies can belong to different threads. **Selected message** returns to the original spot. Switch back to the discussion to see only that thread. This view requires a saved membership check showing that you belong to the chat. It does not mark messages as read in Time.

For the same view in a terminal, use `cu-brief time-thread 123 --nearby`. In MCP, call `time_thread(record_id=123, nearby=True)`. Keep the original record ID. Pass the returned `earlier` value as `--before` or `before`, and `later` as `--after` or `after`. Choose one direction at a time. A null value means you reached the first or last saved message.

The read-only MCP tool `time_thread(record_id, offset=None, limit=6)` and the CLI command `cu-brief time-thread 123` take a local archive ID. The offset counts replies. Limits range from 1 to 20. File counts cover all attachments and the response previews up to four file IDs per post. Use `related_records` for more. These readers work offline. The separate `sync-thread` command uses a provider post ID and accesses Time.

Archive navigation, MCP readers and file actions hide records from chats marked as left by your latest membership check. The data remains on the device. You can still recover a known record explicitly with `cu-brief read ID` from the local terminal.

## Refreshing individual sources

The desktop periodically checks the **local archive** for changes. This picks up imports from another CU Brief process and updates an open search without calling any services. An unchanged archive reuses its last snapshot. The reminder clock and day boundaries still advance. If a separate Time history import is active, a successful recent-message check is labeled separately.

At startup, **My day** flags partial, failed or old imports even if a different source just succeeded. **Sources → Issue log** groups saved warnings by cause and omits provider messages, links and chat identifiers. These are counts of reports. Some reports cover multiple files, and earlier reports can remain after a successful incremental refresh. The latest result, last successful import and account access are shown independently.

Choose the history and content options in **Sources**. Use a single source's refresh button to update just that source, or use the main refresh action for the configured sources. An active import shows elapsed time and reports OCR or speech processing when applicable. When the reader knows the size of the current list, the source row shows checked chats, courses, assignments, folders, calendars, articles, file links or local files. The bar restarts for each list. Reaching the end of a list means it was checked. The separate source result reports whether the update succeeded. An already busy source keeps its previous successful update time.

**New entries only** checks every joined Time conversation, including older threads. It can fetch the next conversation’s updates or first page while processing the current conversation. This uses at most two HTTP sessions for the pass and writes to the archive in order. A refresh during a separate history import stays single-session. An incomplete thread keeps its previous checkpoint and can be retried.

During **New entries only**, a verified Time handle can be reused for 24 hours within the same account. The local cache keeps at most 4,096 handles, their account-scoped fingerprints and check times. Expired entries are cleared on the next completed Time pass. Full history requests current names again. It shares a second connection between independent thread and sender lookups, keeping at most two requests in flight. Replies already present in the page avoid another thread request. A single-thread refresh fetches names independently.

Time validates the membership response before changing visibility. It writes only new joins, departures and returns. A malformed or contradictory snapshot leaves the previous list in place.

The Time reader checks channel and message IDs, supplied timestamps, file lists and message references before applying history pages, incremental updates or replies. An inconsistent page keeps the last good cursor and prevents a cleanup of the affected chat. A confirmed empty chat can still be reconciled in **Full history**. The importer prepares small groups of posts outside the database write lock, commits them together and reuses unchanged rows. Larger incremental pages check which posts are already saved in one lookup per page. New files on older posts are still processed. It also avoids rewriting cached mail, calendar and document bodies simply to confirm they are still present.

**New entries only** keeps earlier iCal documents and files unchanged, while rebuilding the active agenda when a complete calendar feed changes. Moved dates stay available as **Earlier date** in Archive. Cancelled and earlier dates have no meeting action. Separate events can share a time. Full history reconciles the original records and removes obsolete dates.

Calendar confirms a missing calendar against the Yandex account list before removing it during a history refresh. An empty account list, incomplete CalDAV listing, or malformed event triggers a warning in **Sources** and leaves earlier events available. A valid calendar with no remaining events can still clear removed dates. The web view for shared calendars covers 365 days each way and preserves earlier records outside that range.

Mail checks each folder in batches of up to 100 message IDs. When Yandex provides a count, **Sources** shows how many emails have been checked in that folder, including those already archived. The reader can overlap two downloads using separate sessions. Only messages advertised at 4 MiB or less qualify for read-ahead. Parsing and database writes stay in order. Missing or inconsistent lists stop reconciliation for the affected folder. A confirmed sign-in failure stops the Mail import. Recognized sign-in notifications are redacted even when only a preview is available.

Time reports missing attachments separately from the chat history. Expand the warning under **Time** to open the original messages and see when each file is eligible for another try. For a confirmed HTTP 404 or 410 without an earlier usable copy, incremental refreshes wait 24 hours before trying the file again. They can recover up to 16 older gaps per pass even if the post no longer appears in recent activity. Leaving a conversation excludes its files. **Full history** checks current references immediately. Access restrictions, incomplete threads and temporary errors still surface as import problems.

LMS checks older lessons for new materials and existing tasks for new comments, even in **New entries only**. Independent reads overlap in pairs. A history or single-assignment refresh opens task details while waiting for the first page of comments. The single-assignment refresh verifies the course and exercise before fetching lesson materials. Database writes stay on the main importer thread.

**Sources** marks a confirmed session failure immediately, even while the next source is running. An access check started before the failure cannot clear it. After stopping an import, use **Check access** to verify the current session. Skipped services keep their previous successful time and any outstanding warnings.

If an authenticated service returns HTTP 401 or Yandex sends the reader to sign-in, CU Brief stops that source and continues with the remaining ones. Previous records and the last successful update are preserved. Choose **Sign in** on an affected row to reconnect, then **Refresh** to retry. The Calendar action checks the shared Yandex sign-in for Mail and Calendar. Reconnecting first tests read access with the saved session. A restricted file or a temporary outage alone does not trigger a new login.

The handbook reader uses up to three connections for article reads. Each worker reuses its own session for the duration of a scan. Public downloads and LMS file downloads use separate, anonymous connections, grouped by origin within one job. Cookies from one file or article are cleared before the next request. Cached originals skip these downloads.

Handbook articles and their externally hosted PDFs have separate status. When a CU file server returns HTTP 403, 404 or 410, expand the file warning to see affected links and the next retry time. Routine refreshes wait 24 hours before retrying that file. **Full history** can retry sooner. Other download errors and missing articles can still make a sync partial.

The same 24-hour retry rule applies to public files on `static.centraluniversity.ru` linked from LMS, Mail and joined Time chats. **Sources** keeps these warnings next to their service. Expand a warning to see the file, the HTTP status, the next eligible retry time and a link to the original message or course page when available. `cu-brief status` reports `unavailable_linked_files` separately. Use **Full history** or `cu-brief save-files --source time` to retry early. Temporary network failures still appear as partial imports.

A full handbook refresh keeps saved originals when an article loses a link. Expand **Earlier attachments** on the article or use **Archive → Files only** to find them. These copies keep their original record IDs and stay separate from the current article's files. The read-only `local_originals` tool identifies them as `archived attachment` with a separate `retained` count. If the same link returns, the existing copy becomes current again.

## Local access

From the package or source directory:

```sh
uv run --frozen cu-brief status
uv run --frozen cu-brief search "deadline"
uv run --frozen cu-brief read 1
```

For agent access, configure your MCP client to launch the installed `cu-brief` executable with the single argument `mcp`, using stdio. The executable is in `.venv/bin/` on Unix or `.venv\Scripts\` on Windows. The desktop and MCP can use the same local archive. Give this access only to a client you trust with your academic records. Remote AI providers used by that client may receive returned text. Time message delivery requires human review in the native window. Put the desktop executable on PATH or set `CU_BRIEF_DESKTOP` in the MCP client's environment for draft review.

| System | Default archive |
| --- | --- |
| Linux | `$XDG_DATA_HOME/cu-brief` or `~/.local/share/cu-brief` |
| macOS | `~/Library/Application Support/cu-brief` |
| Windows | `%LOCALAPPDATA%\cu-brief` |

`CU_BRIEF_HOME` overrides the archive directory. `CU_PROXY` optionally configures a proxy. `CU_COURSEWORK_HOME` opts into matching local coursework filenames for assignment checklists. Originals need a filesystem with hard-link support. Treat the archive and files as private.

Use `uv run --frozen cu-brief sync --saved-files --content ocr` to retry failed extraction on saved originals offline. Use `--source time` to limit the scope, or `--content all` to include speech. Use `save-files` first for missing originals.

## Development

The source launcher checks the locked Cargo build on each run. Packaged launchers use the included desktop binary. Keep the release allowlist in `packaging/reader-files.txt` in sync with runtime Python modules and the sign-in script. The bundle tests check completeness and reject redirected files.

```sh
uv sync --frozen
uv run --frozen python -m unittest discover -s tests
cargo test --locked --manifest-path apps/desktop/Cargo.toml
cargo build --release --locked --manifest-path apps/desktop/Cargo.toml
```

CU Brief's app code is [MIT licensed](LICENSE). Bundled fonts have their own notices under `apps/desktop/assets/`. The binary packages include third-party notices. Course materials belong to their respective owners.
