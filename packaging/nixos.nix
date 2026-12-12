{ pkgs ? import <nixpkgs> {} }:
pkgs.mkShell {
  packages = with pkgs; [ python3 uv chromium nodejs ];
  CU_BRIEF_LOADER = pkgs.stdenv.cc.bintools.dynamicLinker;
  LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath (with pkgs; [
    stdenv.cc.cc.lib openssl zlib vulkan-loader wayland libxkbcommon
    libX11 libXcursor libXi libXrandr libxcb
  ]);
  UV_PYTHON = "${pkgs.python3}/bin/python3";
  UV_PYTHON_DOWNLOADS = "never";
  CU_CHROME = "${pkgs.chromium}/bin/chromium";
  PLAYWRIGHT_NODEJS_PATH = "${pkgs.nodejs}/bin/node";
}
