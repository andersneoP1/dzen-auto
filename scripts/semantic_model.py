"""Однократная явная загрузка открытых весов. Запускается отдельно от редакции."""

import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
DIRECTORY = Path(__file__).resolve().parents[1] / "local" / "minilm"
FILES = {
    "onnx/model_quint8_avx2.onnx": "98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f",
    "tokenizer.json": "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
}


def install() -> None:
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        path = DIRECTORY / Path(name).name
        if path.exists():
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError(f"Файл уже существует и отличается: {path.name}")
            continue
        url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}"
        with NamedTemporaryFile(dir=DIRECTORY, delete=False) as file:
            tmp = Path(file.name)
        try:
            checksum = hashlib.sha256()
            with httpx.stream(
                "GET", url, timeout=90, follow_redirects=True, trust_env=False
            ) as response:
                response.raise_for_status()
                with tmp.open("wb") as stream:
                    for part in response.iter_bytes():
                        checksum.update(part)
                        stream.write(part)
            if checksum.hexdigest() != digest:
                raise ValueError(f"Не совпала контрольная сумма {path.name}")
            tmp.rename(path)
            print("Проверен", path.name)
        finally:
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        install()
    except httpx.HTTPError as error:
        raise SystemExit("Загрузка прервана: " + type(error).__name__) from None
