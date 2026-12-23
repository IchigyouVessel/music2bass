from __future__ import annotations

MODES = ("stems", "bass_remix", "melody_bass")

MODE_LABELS = {
    "stems": "分离音轨",
    "bass_remix": "改写为 Bass Version",
    "melody_bass": "主旋律改成贝斯",
}

STAGES_BY_MODE = {
    "stems": ["queued", "separating", "transcribing", "scoring", "exporting", "succeeded"],
    "bass_remix": [
        "queued",
        "separating",
        "analyzing",
        "generating_bass",
        "mixing",
        "scoring",
        "exporting",
        "succeeded",
    ],
    "melody_bass": [
        "queued",
        "separating",
        "analyzing",
        "transcribing",
        "arranging",
        "mixing",
        "scoring",
        "exporting",
        "succeeded",
    ],
}

STAGE_LABELS = {
    "queued": "排队等待",
    "separating": "分离音轨",
    "transcribing": "音高转录",
    "analyzing": "分析节拍与和弦",
    "generating_bass": "生成新贝斯线",
    "arranging": "主旋律改编为贝斯",
    "mixing": "合成并混音",
    "scoring": "量化与指法",
    "exporting": "导出并校验谱面",
    "succeeded": "已完成",
    "failed": "失败",
}

STAGE_PROGRESS = {
    "queued": 0,
    "separating": 5,
    "transcribing": 60,
    "analyzing": 56,
    "generating_bass": 68,
    "arranging": 68,
    "mixing": 78,
    "scoring": 90,
    "exporting": 95,
    "succeeded": 100,
}

STEM_ORDER = ("vocals", "drums", "bass", "guitar", "piano", "other")

STEM_LABELS = {
    "vocals": "人声",
    "drums": "鼓",
    "bass": "贝斯",
    "guitar": "吉他",
    "piano": "钢琴",
    "other": "其他伴奏",
}

OPEN_MIDI = (28, 33, 38, 43)
STRING_NAMES = ("E1", "A1", "D2", "G2")
TUNING_NAME = "Standard 4-string bass (E1 A1 D2 G2)"
PPQ = 960
TICKS_PER_16TH = 240

NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def note_name(midi: int) -> str:
    octave = int(midi) // 12 - 1
    return f"{NOTE_NAMES[int(midi) % 12]}{octave}"


def mode_label(mode: str) -> str:
    return MODE_LABELS.get(mode, mode)
