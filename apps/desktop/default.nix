{ pkgs ? import <nixpkgs> {} }:
let
  inherit (pkgs) lib;
  desktopLibs = with pkgs; [ vulkan-loader wayland libxkbcommon libX11 libXcursor libXi libXrandr libxcb ];
in pkgs.rustPlatform.buildRustPackage {
  pname = "cu-brief-desktop";
  version = "0.1.1";
  src = lib.cleanSourceWith {
    src = ./.;
    filter = path: type: baseNameOf path != "target" && lib.cleanSourceFilter path type;
  };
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
