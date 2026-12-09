{ pkgs ? import <nixpkgs> {} }:
let
  speechModel = pkgs.fetchurl {
    url = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base-q5_1.bin";
    hash = "sha256-Qi8a5FKt5vMKAE1+XGpDGV5EM7w3C/I/rJzFkfAaiJg=";
  };
  modelDir = pkgs.runCommand "cu-brief-speech-model" {} ''
    mkdir -p "$out/share/cu-brief"
    ln -s ${speechModel} "$out/share/cu-brief/whisper-base.bin"
  '';
in pkgs.buildEnv {
  name = "cu-brief-file-readers";
  paths = [
    (pkgs.tesseract.override { enableLanguages = [ "eng" "rus" ]; })
    modelDir
    pkgs.whisper-cpp
    pkgs.poppler-utils
  ];
  pathsToLink = [ "/bin" "/share/cu-brief" ];
}
