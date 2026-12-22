#!/usr/bin/env python
"""Create Music2Bass's original, redistributable synthetic band demo (no third-party samples).

All tones/noise are generated deterministically with numpy/scipy. The output is a 100 BPM,
4/4, eight-bar C–Am–F–G loop with drums, an old synth bass, chord layers, an arpeggio and a
vocal-like lead. It is intentionally a synthetic test fixture, not a claim about real music.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy import signal

SR = 44100
BPM = 100.0
BEAT = 60.0 / BPM
FIRST_BEAT = 0.55
BAR = 4.0 * BEAT
PROGRESSION = [
    # symbol, bass root MIDI, chord voicing MIDI
    ("C", 36, [48, 52, 55, 60]),
    ("Am", 33, [45, 48, 52, 57]),
    ("F", 29, [41, 45, 48, 53]),
    ("G", 31, [43, 47, 50, 55]),
] * 2
LEAD = [
    (76, 79),  # C: E5, G5
    (76, 72),  # Am: E5, C5
    (69, 72),  # F: A4, C5
    (74, 71),  # G: D5, B4
] * 2
ARP_ORDER = [0, 2, 1, 3, 2, 1, 3, 2]


def midi_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((midi - 69.0) / 12.0))


def pan_gains(pan: float) -> tuple[float, float]:
    angle = (max(-1.0, min(1.0, pan)) + 1.0) * math.pi / 4.0
    return math.cos(angle), math.sin(angle)


def add_panned(buffer: np.ndarray, sample: np.ndarray, start_sec: float, pan: float = 0.0, gain: float = 1.0) -> None:
    start = int(round(start_sec * SR))
    if start >= len(buffer) or start + len(sample) <= 0:
        return
    if start < 0:
        sample = sample[-start:]
        start = 0
    end = min(len(buffer), start + len(sample))
    left, right = pan_gains(pan)
    chunk = sample[: end - start] * gain
    buffer[start:end, 0] += chunk * left
    buffer[start:end, 1] += chunk * right


def attack_release(n: int, attack_sec: float, release_sec: float) -> np.ndarray:
    env = np.ones(n, dtype=np.float64)
    a = min(n, max(1, int(attack_sec * SR)))
    r = min(n, max(1, int(release_sec * SR)))
    env[:a] *= np.linspace(0.0, 1.0, a, endpoint=False)
    env[-r:] *= np.linspace(1.0, 0.0, r, endpoint=True)
    return env


def make_kick(amp: float = 1.0) -> np.ndarray:
    n = int(0.35 * SR)
    t = np.arange(n) / SR
    phase = 2 * np.pi * (48.0 * t + (105.0 - 48.0) * 0.085 * (1 - np.exp(-t / 0.085)))
    body = np.sin(phase) * np.exp(-t / 0.14)
    click = np.sin(2 * np.pi * 1800 * t) * np.exp(-t / 0.004) * 0.22
    return amp * (body + click)


def make_snare(rng: np.random.Generator) -> np.ndarray:
    n = int(0.24 * SR)
    t = np.arange(n) / SR
    noise = rng.standard_normal(n)
    sos = signal.butter(2, [1100, 5200], btype="bandpass", fs=SR, output="sos")
    noise = signal.sosfilt(sos, noise)
    noise = noise * np.exp(-t / 0.075)
    tone = np.sin(2 * np.pi * (188 * t + 26 * (1 - np.exp(-t / 0.018)))) * np.exp(-t / 0.07) * 0.55
    return 0.52 * noise + 0.34 * tone


def make_hat(rng: np.random.Generator, open_hat: bool = False) -> np.ndarray:
    decay = 0.13 if open_hat else 0.028
    n = int((0.42 if open_hat else 0.11) * SR)
    t = np.arange(n) / SR
    noise = rng.standard_normal(n)
    sos = signal.butter(2, 5600, btype="highpass", fs=SR, output="sos")
    noise = signal.sosfilt(sos, noise) * np.exp(-t / decay)
    return noise * (0.25 if open_hat else 0.19)


def make_bass_note(midi: int, duration: float) -> np.ndarray:
    n = int((duration + 0.08) * SR)
    t = np.arange(n) / SR
    f = midi_hz(midi)
    osc = (
        np.sin(2 * np.pi * f * t)
        + 0.42 * np.sin(2 * np.pi * 2 * f * t + 0.25)
        + 0.24 * np.sin(2 * np.pi * 3 * f * t + 0.6)
        + 0.10 * np.sin(2 * np.pi * 4 * f * t + 0.1)
    )
    env = np.minimum(1.0, t / 0.006)
    env *= 0.58 + 0.42 * np.exp(-t / 0.22)
    release = np.ones(n)
    tail = int(0.08 * SR)
    release[-tail:] = np.linspace(1.0, 0.0, tail) ** 1.4
    sos = signal.butter(2, 920, btype="low", fs=SR, output="sos")
    return 0.34 * signal.sosfilt(sos, osc * env * release)


def make_pad_note(midi: int, duration: float, amp: float = 1.0) -> np.ndarray:
    n = int((duration + 0.2) * SR)
    t = np.arange(n) / SR
    f = midi_hz(midi)
    osc = (
        np.sin(2 * np.pi * f * t + 0.1)
        + 0.34 * np.sin(2 * np.pi * 2 * f * t + 0.4)
        + 0.16 * np.sin(2 * np.pi * 3 * f * t + 1.1)
        + 0.07 * np.sin(2 * np.pi * 4 * f * t + 0.2)
    )
    env = attack_release(n, 0.12, 0.2)
    env *= 0.82 + 0.18 * np.sin(2 * np.pi * 0.23 * t + midi * 0.2)
    return 0.075 * amp * osc * env


def make_pluck(midi: int, duration: float, amp: float = 1.0, bright: float = 1.0) -> np.ndarray:
    n = int(duration * SR)
    t = np.arange(n) / SR
    f = midi_hz(midi)
    osc = (
        np.sin(2 * np.pi * f * t)
        + 0.44 * bright * np.sin(2 * np.pi * 2 * f * t + 0.1)
        + 0.22 * bright * np.sin(2 * np.pi * 3 * f * t + 0.35)
        + 0.12 * bright * np.sin(2 * np.pi * 4 * f * t + 0.5)
    )
    env = np.minimum(1.0, t / 0.004) * (0.24 + 0.76 * np.exp(-t / 0.22))
    tail = int(0.04 * SR)
    env[-tail:] *= np.linspace(1.0, 0.0, tail)
    return amp * osc * env


def make_lead(midi: int, duration: float) -> np.ndarray:
    n = int((duration + 0.12) * SR)
    t = np.arange(n) / SR
    f = midi_hz(midi)
    vibrato = 1.0 + 0.0035 * np.sin(2 * np.pi * 5.1 * t) * np.clip((t - 0.12) / 0.25, 0, 1)
    phase = 2 * np.pi * f * np.cumsum(vibrato) / SR
    osc = (
        np.sin(phase)
        + 0.42 * np.sin(2 * phase + 0.2)
        + 0.2 * np.sin(3 * phase + 0.4)
        + 0.09 * np.sin(4 * phase + 0.6)
        + 0.04 * np.sin(5 * phase + 0.1)
    )
    env = np.minimum(1.0, t / 0.035) * (0.72 + 0.28 * np.exp(-t / 0.35))
    tail = int(0.12 * SR)
    env[-tail:] *= np.linspace(1.0, 0.0, tail)
    return 0.115 * osc * env


def render_demo() -> tuple[np.ndarray, dict[str, np.ndarray]]:
    rng = np.random.default_rng(20261222)
    duration = FIRST_BEAT + len(PROGRESSION) * BAR + 0.8
    n = int(round(duration * SR))
    stems = {name: np.zeros((n, 2), dtype=np.float64) for name in ("drums", "bass", "chords", "lead", "arp")}
    drums, bass, chords, lead, arp = (stems[k] for k in ("drums", "bass", "chords", "lead", "arp"))
    kick, snare = make_kick(), make_snare(rng)
    hat, open_hat = make_hat(rng), make_hat(rng, open_hat=True)
    for bar_index, (symbol, root, voicing) in enumerate(PROGRESSION):
        bar_start = FIRST_BEAT + bar_index * BAR
        # --- drums ---
        for beat_index in range(4):
            bt = bar_start + beat_index * BEAT
            if beat_index in (0, 2):
                add_panned(drums, kick, bt, 0.0, 0.82)
            if beat_index in (1, 3):
                add_panned(drums, snare, bt, 0.03, 0.72)
            add_panned(drums, hat, bt, 0.28, 0.72)
            add_panned(drums, hat, bt + 0.5 * BEAT, -0.15, 0.58)
        if bar_index % 2 == 1:
            add_panned(drums, open_hat, bar_start + 3.5 * BEAT, 0.25, 0.55)
            add_panned(drums, kick, bar_start + 3.5 * BEAT, 0.0, 0.45)
        if bar_index in (0, 4):
            crash_n = int(1.25 * SR)
            crash_t = np.arange(crash_n) / SR
            crash = signal.sosfilt(
                signal.butter(2, 4200, btype="highpass", fs=SR, output="sos"),
                rng.standard_normal(crash_n),
            ) * np.exp(-crash_t / 0.42)
            add_panned(drums, crash * 0.2, bar_start, -0.25, 0.8)
        # --- old bass ---
        pattern = [(0.0, 1.32), (1.5, 0.44), (2.0, 1.32), (3.5, 0.44)]
        for start_beat, length_beats in pattern:
            note = make_bass_note(root, length_beats * BEAT)
            add_panned(bass, note, bar_start + start_beat * BEAT, 0.0, 1.0)
        # --- pads / keys ---
        for j, pitch in enumerate(voicing):
            pad = make_pad_note(pitch, BAR, 0.72)
            add_panned(chords, pad, bar_start - 0.035, [-0.32, 0.2, -0.08, 0.34][j], 1.0)
        for strike_beat in (0.0, 1.5, 2.5, 3.5):
            for j, pitch in enumerate(voicing):
                pluck = make_pluck(pitch + 12, 0.48, 0.17, 0.9)
                add_panned(
                    chords, pluck,
                    bar_start + strike_beat * BEAT + j * 0.012,
                    [0.35, -0.3, 0.16, -0.12][j],
                    0.8,
                )
        # --- arpeggio (guitar/other-like plucks) ---
        for eighth in range(8):
            pitch = voicing[ARP_ORDER[eighth]] + 12
            note = make_pluck(pitch, 0.34, 0.11, 1.15)
            add_panned(
                arp, note, bar_start + eighth * 0.5 * BEAT + 0.008,
                0.46 if eighth % 2 == 0 else -0.42, 0.9,
            )
        # --- vocal-like lead (two longer notes per bar) ---
        first_lead, second_lead = LEAD[bar_index]
        add_panned(lead, make_lead(first_lead, 1.72 * BEAT), bar_start + 0.04, -0.08, 1.0)
        add_panned(lead, make_lead(second_lead, 1.62 * BEAT), bar_start + 2.0 * BEAT + 0.04, 0.12, 1.0)
        # A small upper harmony on the last bar so the ending resolves to C.
        if bar_index == len(PROGRESSION) - 1:
            add_panned(lead, make_lead(72, 1.6 * BEAT), bar_start + 2.0 * BEAT + 0.04, -0.25, 0.45)
            add_panned(lead, make_lead(76, 1.6 * BEAT), bar_start + 2.0 * BEAT + 0.04, 0.25, 0.4)
    mix = sum(stems.values())
    peak = float(np.max(np.abs(mix)))
    mix = mix * (0.89 / peak)
    fade = int(0.02 * SR)
    mix[:fade] *= np.linspace(0.0, 1.0, fade)[:, None]
    mix[-fade:] *= np.linspace(1.0, 0.0, fade)[:, None]
    return mix.astype(np.float32), {k: v * (0.89 / peak) for k, v in stems.items()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="samples/demo_band.wav")
    args = parser.parse_args()
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    mix, _ = render_demo()
    sf.write(str(out_path), mix, SR, subtype="PCM_16", format="WAV")
    duration = len(mix) / SR
    print(f"Wrote {out_path} ({len(mix)} frames, {duration:.2f}s, {SR} Hz stereo PCM16, 100 BPM, C-Am-F-G x2)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

