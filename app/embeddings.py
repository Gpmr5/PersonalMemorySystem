from functools import lru_cache
from hashlib import file_digest
import os
from pathlib import Path


class SemanticUnavailable(Exception):
    pass


def fingerprint(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


class E5Encoder:
    def __init__(self, directory: Path):
        model = directory / "model_quantized.onnx"
        tokenizer = directory / "tokenizer.json"
        if not model.is_file() or not tokenizer.is_file():
            raise SemanticUnavailable("Локал embedding загварын файлууд олдсонгүй.")
        try:
            self.version = "multilingual-e5-small:mean-pool-v1:" + ":".join(
                fingerprint(path) for path in (model, tokenizer)
            )
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer

            self.np = np
            self.tokenizer = Tokenizer.from_file(str(tokenizer))
            self.tokenizer.enable_truncation(max_length=512)
            self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"))
            ort.disable_telemetry_events()
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            self.session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
            self.input_names = {item.name for item in self.session.get_inputs()}
        except Exception as exc:
            raise SemanticUnavailable("Локал embedding загварыг ачаалж чадсангүй.") from exc

    def encode(self, texts: list[str], *, query: bool):
        np = self.np
        prefix = "query: " if query else "passage: "
        try:
            tokens = self.tokenizer.encode_batch([prefix + text for text in texts])
            arrays = {
                "input_ids": [item.ids for item in tokens],
                "attention_mask": [item.attention_mask for item in tokens],
                "token_type_ids": [item.type_ids for item in tokens],
            }
            inputs = {key: np.asarray(arrays[key], dtype=np.int64) for key in self.input_names}
            hidden = self.session.run(["last_hidden_state"], inputs)[0]
            mask = np.asarray(arrays["attention_mask"], dtype=np.float32)[..., None]
            vectors = (hidden * mask).sum(axis=1) / mask.sum(axis=1).clip(min=1)
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            if vectors.shape != (len(texts), 384) or not np.isfinite(norms).all() or (norms <= 1e-12).any():
                raise ValueError("The model did not produce valid 384-dimensional embeddings")
            return np.ascontiguousarray(vectors / norms, dtype=np.float32)
        except Exception as exc:
            raise SemanticUnavailable("Embedding тооцоолол амжилтгүй боллоо.") from exc


@lru_cache(maxsize=1)
def load_encoder(directory: Path) -> E5Encoder:
    return E5Encoder(directory)


def get_encoder() -> E5Encoder:
    configured = os.environ.get("MEMORY_MODEL_DIRECTORY")
    if not configured:
        raise SemanticUnavailable("MEMORY_MODEL_DIRECTORY is not configured")
    return load_encoder(Path(configured).resolve())
