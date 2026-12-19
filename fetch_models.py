"""Fetch the public model files omitted from Git. No provider account needed."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
import shutil
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parent
SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
MINILM = ("https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/"
          "1110a243fdf4706b3f48f1d95db1a4f5529b4d41/")
SPEAKER = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
LISTENING = {
    SPEAKER: SHERPA + "speaker-recongition-models/" + SPEAKER,
    "minilm.onnx": MINILM + "onnx/model_quint8_avx2.onnx",
    "tokenizer.json": MINILM + "tokenizer.json",
    "silero_vad.onnx": SHERPA + "asr-models/silero_vad.onnx",
}
WHISPER = "ggml-base.en-q5_1.bin"
KOKORO = "kokoro-int8-multi-lang-v1_0"
VOSK = "vosk-model-small-en-us-0.15"


def verify(path, digest):
    checksum = sha256()
    with path.open("rb") as data:
        for block in iter(lambda: data.read(1024 * 1024), b""):
            checksum.update(block)
    if checksum.hexdigest() != digest:
        raise SystemExit(f"Checksum mismatch for {path.name}. Remove the bad file and retry.")


def download(url, path, digest):
    if path.is_file():
        verify(path, digest)
        return
    print(f"Downloading {path.name}", flush=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        partial = Path(tmp) / path.name
        request = Request(url, headers={"User-Agent": "HeyChat-model-installer/1"})
        with urlopen(request, timeout=90) as source, partial.open("wb") as dest:
            shutil.copyfileobj(source, dest)
        verify(partial, digest)
        partial.replace(path)


def unpack(url, digest, folder, archive_root, required):
    target = ROOT / folder
    if target.exists():
        if not all((target / entry).is_file() for entry in required):
            raise SystemExit(f"Incomplete {folder} folder. Move it aside and retry.")
        return
    with TemporaryDirectory(dir=ROOT) as tmp:
        archive = Path(tmp) / url.rsplit("/", 1)[-1]
        download(url, archive, digest)
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(tmp)
        else:
            with tarfile.open(archive) as bundle:
                if hasattr(tarfile, "data_filter"):
                    bundle.extractall(tmp, filter="data")
                else:
                    for item in bundle:
                        name = Path(item.name)
                        if name.is_absolute() or ".." in name.parts or not (item.isfile() or item.isdir()):
                            raise SystemExit("Unexpected model archive entry")
                        bundle.extract(item, tmp)
        extracted = Path(tmp) / archive_root
        if not all((extracted / entry).is_file() for entry in required):
            raise SystemExit(f"Missing files in {archive.name}")
        extracted.rename(target)


def main():
    listening = ROOT / "listening"
    for row in (listening / "SHA256SUMS").read_text().splitlines():
        digest, name = row.split()
        if name in LISTENING:
            download(LISTENING[name], listening / name, digest)
        elif name == "intent.npy":
            verify(listening / name, digest)
        else:
            raise SystemExit(f"Unexpected model {name}")
    download("https://huggingface.co/ggerganov/whisper.cpp/resolve/main/" + WHISPER,
             ROOT / WHISPER, "4baf70dd0d7c4247ba2b81fafd9c01005ac77c2f9ef064e00dcf195d0e2fdd2f")
    unpack("https://alphacephei.com/vosk/models/" + VOSK + ".zip",
           "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498",
           "vosk-model", VOSK, ["am/final.mdl", "conf/model.conf", "graph/HCLr.fst"])
    unpack(SHERPA + "tts-models/" + KOKORO + ".tar.bz2",
           "72c347230107ef8a31098ec4d468a605244beef5f1ed00db97efa13518800653",
           "kokoro", KOKORO, ["model.int8.onnx", "voices.bin", "tokens.txt", "lexicon-us-en.txt"])


if __name__ == "__main__":
    main()
