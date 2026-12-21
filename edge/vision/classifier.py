"""Phase 1 multi-head classifier on the edge (docs/03, docs/05 §3), on any Backend."""

from collections.abc import Mapping, Sequence

import cv2
import numpy as np

from .backends import Backend, order_outputs

HEADS = ("espece", "sante", "classe")  # order of the exported outputs (vision.datasets.dataset)


def softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max(1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(1, keepdims=True)


def entropy(p: np.ndarray) -> np.ndarray:
    """Entropy of each row, normalized to [0, 1] by log(k)."""
    k = p.shape[1]
    h = -(p * np.log(np.clip(p, 1e-12, 1))).sum(1)
    return h / np.log(k) if k > 1 else np.zeros(len(p))


def head_temperatures(temperature: float | Mapping[str, float] | None) -> dict[str, float]:
    """Temperature of every head, 1 when not given. A bare number is the one of the sante head
    (bundles written before docs/22 L12)."""
    if temperature is None:
        temperature = {}
    elif not isinstance(temperature, Mapping):
        temperature = {"sante": temperature}
    out = {h: float(temperature.get(h, 1.0)) for h in HEADS}
    if any(not np.isfinite(t) or t <= 0 for t in out.values()):
        raise ValueError(f"température invalide : {dict(temperature)}")
    return out


class EdgeClassifier:
    """Crops -> per-crop dict: espece/sante/classe, their confidences, p_anormal, and the
    normalized entropy of sante (uncertainty used by active learning, docs/05 §5).

    labels: LabelSpace.to_dict() of the checkpoint (stored in the bundle manifest).
    temperature: per head divisor of the logits (post-hoc calibration, vision.eval.temperature);
    a bare number applies to sante only.
    """

    def __init__(
        self,
        backend: Backend,
        labels: dict,
        batch: int = 16,
        temperature: float | Mapping[str, float] | None = None,
    ):
        self.backend, self.batch = backend, batch
        self.temperature = head_temperatures(temperature)
        self.vocab = {
            "espece": labels["especes"],
            "sante": labels["sante"],
            "classe": labels["classes"],
        }
        self.sizes = {h: len(self.vocab[h]) for h in HEADS}
        self.i_anormal = list(self.vocab["sante"]).index("anormal")
        h, w = backend.input_size
        self.size = (w, h)

    def logits(self, crops: Sequence[np.ndarray]) -> dict[str, np.ndarray]:
        """Raw logits per head, before the temperature; one batch at most."""
        # Same resize as the eval transform of training (albumentations Resize, bilinear).
        x = np.stack([cv2.resize(c, self.size, interpolation=cv2.INTER_LINEAR) for c in crops])
        out = order_outputs(self.backend.output_names, self.backend(x), self.sizes)
        return {h: np.asarray(z, np.float32) for h, z in zip(HEADS, out, strict=True)}

    def __call__(self, crops: Sequence[np.ndarray]) -> list[dict]:
        out = []
        for i in range(0, len(crops), self.batch):
            logits = self.logits(crops[i : i + self.batch])
            probs = {h: softmax(z / self.temperature[h]) for h, z in logits.items()}
            h_sante = entropy(probs["sante"])
            for j in range(len(h_sante)):
                row: dict = {}
                for h in HEADS:
                    k = int(probs[h][j].argmax())
                    row[h], row[f"{h}_conf"] = self.vocab[h][k], float(probs[h][j, k])
                row["p_anormal"] = float(probs["sante"][j, self.i_anormal])
                row["entropie"] = float(h_sante[j])
                out.append(row)
        return out
