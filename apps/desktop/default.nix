{ pkgs ? import <nixpkgs> {} }:
let
  inherit (pkgs) lib;
  desktopLibs = with pkgs; [ vulkan-loader wayland libxkbcommon libX11 libXcursor libXi libXrandr libxcb ];
in pkgs.rustPlatform.buildRustPackage {
  pname = "cu-brief-desktop";
  version = "0.2.0";
  # Rust embeds the same assessment, file type and chat definitions as the reader.
  src = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./Cargo.toml ./Cargo.lock ./src ./tests ./assets ./ru.cu_brief.Desktop.desktop
      ../../cu_brief/assessment_terms.json
      ../../cu_brief/file_formats.json
      ../../cu_brief/time_chats.sql
    ];
  };
  sourceRoot = "source/apps/desktop";
  cargoLock.lockFile = ./Cargo.lock;
  nativeBuildInputs = [ pkgs.makeWrapper ];
  postInstall = ''
    wrapProgram "$out/bin/cu-brief-desktop" --prefix LD_LIBRARY_PATH : ${lib.makeLibraryPath desktopLibs}
    install -Dm644 ru.cu_brief.Desktop.desktop "$out/share/applications/ru.cu_brief.Desktop.desktop"
    install -Dm644 assets/ru.cu_brief.Desktop.svg "$out/share/icons/hicolor/scalable/apps/ru.cu_brief.Desktop.svg"
  '';
  meta.mainProgram = "cu-brief-desktop";
  meta.platforms = lib.platforms.linux;
}
