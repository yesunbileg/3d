import struct

import pytest

from gametoblend.unity import extract
from tests.fixture import CAB, RES, bundle, serialize, tone


def riff(chunks):
    body = b"WAVE" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def test_streamed_wav_exports_original_bytes_with_odd_metadata(tmp_path):
    audio = tone()
    metadata = b"JUNK\x03\x00\x00\x00abc\x00"
    original = riff((audio[12:36], metadata, audio[36:]))
    entry, stage = read_audio(tmp_path, original)
    assert entry["status"] == "FILE"
    assert (stage / entry["staged_file"]).read_bytes() == original
    assert entry["file_meta"]["sample_rate"] == 8000


@pytest.mark.parametrize(
    "invalid",
    [
        pytest.param(lambda wav: wav[:-2], id="truncated-stream"),
        pytest.param(lambda wav: riff((wav[12:36],)), id="no-audio-data"),
        pytest.param(lambda wav: riff((wav[36:],)), id="no-format"),
        pytest.param(
            lambda wav: riff((wav[12:36], b"data\xff\xff\xff\xff" + wav[44:])),
            id="chunk-claims-more-than-container",
        ),
    ],
)
def test_malformed_original_wav_does_not_get_published(tmp_path, invalid):
    entry, stage = read_audio(tmp_path, invalid(tone()))
    assert entry["status"] == "HOLD", entry
    assert "WAV" in entry["reasons"][0]
    assert not list((stage / "files").iterdir())


def read_audio(tmp_path, payload):
    src = tmp_path / "source"
    src.mkdir()
    stage = tmp_path / "stage"
    stage.mkdir()
    (src / "tone.bundle").write_bytes(
        bundle(
            {
                CAB: (serialize({
                    50: ("AudioClip", {
                        "m_Name": "Signal",
                        "m_Channels": 1,
                        "m_Frequency": 8000,
                        "m_Length": 0.2,
                        "m_Resource": {"m_Source": RES, "m_Offset": 0, "m_Size": len(payload)},
                    })
                }), 4),
                RES: (payload, 0),
            }
        )
    )
    result = extract(src, stage, {"unity-native": ["tone.bundle"]}, only="Signal")
    entries = result["entries"]
    assert len(entries) == 1, result
    return entries[0], stage
