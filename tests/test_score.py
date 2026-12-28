"""The two steps that the command line and the app share."""

import json
from copy import deepcopy

import pytest

from legato.score import arrange, prepare
from test_legato import held, transcription


@pytest.fixture
def events(tmp_path):
    path = tmp_path / "events.json"
    path.write_text(json.dumps(transcription([(16, {0: "C:maj"}, held(79)), (16, {}, held(77))])))
    return path


def test_arrange_can_be_repeated(events):
    prepared = prepare(events)
    before = deepcopy(prepared)
    first = arrange(prepared, title="Song")
    assert (first.left_hand, first.melody_octave) == ("blocks", -1)
    assert [n.pitch for n in first.melody] == [67, 65]
    assert [n.pitch for n in arrange(prepared, melody_octave=0).melody] == [79, 77]
    arrange(prepared, half_time=True, fix_chords=True)
    assert prepared == before
    assert arrange(prepared, title="Song").melody == first.melody


def test_problems_are_readable(events, tmp_path):
    with pytest.raises(ValueError, match="could not read"):
        prepare(tmp_path / "missing.json")
    with pytest.raises(ValueError, match="needs a recording"):
        arrange(prepare(events), left_hand="bass")
