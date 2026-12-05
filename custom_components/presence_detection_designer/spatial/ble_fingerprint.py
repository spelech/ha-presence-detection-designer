"""Self-calibrating proxy-to-proxy RF fingerprinting for wall/floor attenuation cancellation."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from .ble_ekf_models import BLERangeMeasurement

# A proxy does not hear its own radio; a device standing right at the proxy reads ~ -48 dBm.
SELF_RSSI_DBM = -48.0
# Rolling median window per (observer_proxy, target_proxy) pair (proxies are stationary).
REF_WINDOW_SIZE = 12
# Reference pair readings older than this are ignored.
REF_MAX_AGE_SEC = 180.0
# RSSI dB mismatch at which similarity drops by 1/e (~6 dB ≈ 2x distance error).
RSSI_SCALE_DB = 6.0
# Only average top-k reference proxies within this fraction of the best similarity score.
TOP_K_NEIGHBORS = 3
MIN_NEIGHBOR_RATIO = 0.35


@dataclass(frozen=True, slots=True)
class ProxyAnchor:
    """Known floorplan geometry for a placed BLE proxy."""

    proxy_id: str
    floor: str
    x_px: float
    y_px: float


@dataclass(frozen=True, slots=True)
class FingerprintFix:
    """2D+Floor position estimate produced by proxy-to-proxy RF fingerprint matching."""

    floor: str
    x_px: float
    y_px: float
    sigma_ft: float
    confidence: float
    matched_proxies: tuple[str, ...]
    floor_scores: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class _PairBuffer:
    samples: deque[float] = field(default_factory=lambda: deque(maxlen=REF_WINDOW_SIZE))
    last_mono: float = 0.0

    def add(self, rssi: float, now_mono: float) -> None:
        self.samples.append(float(rssi))
        self.last_mono = float(now_mono)

    def median_rssi(self, now_mono: float, max_age_sec: float = REF_MAX_AGE_SEC) -> float | None:
        if not self.samples or (now_mono - self.last_mono) > max_age_sec:
            return None
        return float(median(self.samples))


class ProxyRFFingerprinter:
    """Learn live proxy-to-proxy RSSI reference vectors and match tracked devices against them.

    When placed BLE proxies hear each other's advertisements, each proxy builds a live
    RF fingerprint at its known (x, y, floor). Comparing a tracked device's observed RSSI
    vector against those reference vectors cancels out wall/metal/floor attenuation without
    requiring a calibrated path-loss model.
    """

    def __init__(
        self,
        *,
        self_rssi_dbm: float = SELF_RSSI_DBM,
        max_age_sec: float = REF_MAX_AGE_SEC,
        rssi_scale_db: float = RSSI_SCALE_DB,
    ) -> None:
        self._self_rssi_dbm = float(self_rssi_dbm)
        self._max_age_sec = float(max_age_sec)
        self._rssi_scale_db = max(1.0, float(rssi_scale_db))
        # (observer_proxy_id, target_proxy_id) -> _PairBuffer
        self._pairs: dict[tuple[str, str], _PairBuffer] = {}

    @property
    def pair_count(self) -> int:
        """Return total number of tracked proxy-to-proxy RSSI pairs."""
        return len(self._pairs)

    def observe_proxy_pair(
        self,
        observer_proxy_id: str,
        target_proxy_id: str,
        rssi: float,
        now_mono: float,
    ) -> None:
        """Record an RSSI observation of `target_proxy_id` heard by `observer_proxy_id`."""
        obs = str(observer_proxy_id).strip()
        tgt = str(target_proxy_id).strip()
        if not obs or not tgt or obs == tgt:
            return
        key = (obs, tgt)
        buf = self._pairs.get(key)
        if buf is None:
            buf = _PairBuffer()
            self._pairs[key] = buf
        buf.add(float(rssi), float(now_mono))

    def build_reference_vectors(
        self,
        anchors: dict[str, ProxyAnchor],
        now_mono: float,
    ) -> dict[str, dict[str, float]]:
        """Build {target_proxy_id: {observer_proxy_id: median_rssi_dbm}} for active pairs."""
        refs: dict[str, dict[str, float]] = {}
        for (obs, tgt), buf in self._pairs.items():
            if obs not in anchors or tgt not in anchors:
                continue
            med = buf.median_rssi(now_mono, self._max_age_sec)
            if med is None:
                continue
            refs.setdefault(tgt, {})[obs] = med
            # Symmetrize when reverse pair hasn't been heard directly (RF reciprocity)
            if (tgt, obs) not in self._pairs:
                refs.setdefault(obs, {}).setdefault(tgt, med)

        # Inject self-RSSI so a device standing right next to proxy T matches T strongly
        for tgt, vec in refs.items():
            vec[tgt] = self._self_rssi_dbm
        return refs

    def estimate(
        self,
        measurements: list[BLERangeMeasurement],
        anchors: dict[str, ProxyAnchor],
        now_mono: float,
        *,
        max_ble_age_sec: float = 45.0,
    ) -> FingerprintFix | None:
        """Match a device's live per-proxy RSSI vector against learned proxy fingerprints."""
        if not measurements or not anchors or not self._pairs:
            return None

        obs_rssi: dict[str, float] = {}
        for m in measurements:
            if m.rssi is None or m.age_sec > max_ble_age_sec:
                continue
            prev = obs_rssi.get(m.proxy_id)
            if prev is None or float(m.rssi) > prev:
                obs_rssi[m.proxy_id] = float(m.rssi)
        if not obs_rssi:
            return None

        refs = self.build_reference_vectors(anchors, now_mono)
        if not refs:
            return None

        scored_by_floor: dict[str, list[tuple[float, ProxyAnchor]]] = {}
        n_obs = len(obs_rssi)

        for tgt_id, ref_vec in refs.items():
            anchor = anchors.get(tgt_id)
            if anchor is None:
                continue
            common = [pid for pid in obs_rssi if pid in ref_vec]
            if not common:
                continue
            # Require >=2 shared observers when device is heard by >=2 proxies (unless direct hit)
            if n_obs >= 2 and len(common) < 2 and tgt_id not in obs_rssi:
                continue

            mean_abs_err = sum(abs(obs_rssi[pid] - ref_vec[pid]) for pid in common) / len(common)
            coverage = math.sqrt(len(common) / n_obs)
            score = math.exp(-mean_abs_err / self._rssi_scale_db) * coverage
            if score <= 1e-4:
                continue
            scored_by_floor.setdefault(anchor.floor, []).append((score, anchor))

        if not scored_by_floor:
            return None

        # Score each floor by its best matching reference proxy (prevents proxy-count bias)
        floor_scores: dict[str, float] = {
            fl: round(max(sc for sc, _ in items), 4) for fl, items in scored_by_floor.items()
        }
        best_floor = max(floor_scores, key=lambda fl: floor_scores[fl])
        candidates = sorted(scored_by_floor[best_floor], key=lambda item: item[0], reverse=True)
        best_score = candidates[0][0]
        if best_score < 0.08:
            return None

        selected = [
            (sc, anc)
            for sc, anc in candidates[:TOP_K_NEIGHBORS]
            if sc >= best_score * MIN_NEIGHBOR_RATIO
        ]
        w_sum = sum(sc for sc, _ in selected)
        if w_sum <= 0.0:
            return None

        x_px = sum(sc * anc.x_px for sc, anc in selected) / w_sum
        y_px = sum(sc * anc.y_px for sc, anc in selected) / w_sum
        # Confidence bounded to [0.0, 1.0]; sigma_ft tighter when multiple observers agree cleanly
        confidence = max(0.0, min(1.0, best_score))
        sigma_ft = round(max(3.5, 11.0 - 7.0 * confidence), 2)

        return FingerprintFix(
            floor=best_floor,
            x_px=round(x_px, 1),
            y_px=round(y_px, 1),
            sigma_ft=sigma_ft,
            confidence=round(confidence, 4),
            matched_proxies=tuple(anc.proxy_id for _, anc in selected),
            floor_scores=floor_scores,
        )


def build_proxy_anchors(floorplan: dict[str, Any] | None) -> dict[str, ProxyAnchor]:
    """Extract {proxy_id: ProxyAnchor} from a floorplan dict."""
    if not isinstance(floorplan, dict):
        return {}
    out: dict[str, ProxyAnchor] = {}
    for p in floorplan.get("ble_proxies") or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()
        if not pid:
            continue
        out[pid] = ProxyAnchor(
            proxy_id=pid,
            floor=str(p.get("floor") or "main"),
            x_px=float(p.get("x", 0.0)),
            y_px=float(p.get("y", 0.0)),
        )
    return out
