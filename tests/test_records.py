import json
import random

import records

SAMPLE = {"now": 5, "events": [{"id": "a-1", "x": "один"}, {"id": "a-2", "x": "два"}, {"id": "a-2", "x": "дубль"}],
          "ahead": [], "slips": {"open": 1, "s:x": {"q": "w"}}, "areas": ["p", "q"], "checked": None,
          "agents": [{"x": 1}, {"x": 1}], "usage": {"at": "2026-11-30T20:25:47+00:00", "pct": 3}}


def summary(old: dict, new: dict) -> list[str]:
    return records.render(records.changes(records.lines(old), records.lines(new)))


def test_the_lines_carry_the_whole_data() -> None:
    assert records.rebuild(records.lines(SAMPLE)) == SAMPLE


def test_an_insertion_in_the_middle_is_one_added_line() -> None:
    new = dict(SAMPLE, events=[SAMPLE["events"][0], {"id": "a-9", "x": "новое"}, *SAMPLE["events"][1:]],
               agents=[{"x": 0}, *SAMPLE["agents"]])
    assert summary(SAMPLE, new) == ['+ events[a-9]\t{"id":"a-9","x":"новое"}', '+ agents[#' +
                                    records.lines({"a": [{"x": 0}]})[0].split("[#")[1].split("\t")[0] + '\t{"x":0}']


def test_one_changed_field_is_one_line_with_that_field() -> None:
    new = dict(SAMPLE, events=[{"id": "a-1", "x": "один", "end": 5}, *SAMPLE["events"][1:]])
    assert summary(SAMPLE, new) == ["~ events[a-1].end: (нет) → 5"]


def test_the_snapshots_own_stamps_are_left_out_only_while_they_are_stamps() -> None:
    assert summary(SAMPLE, dict(SAMPLE, now=6, usage={"at": "2026-11-30T21:25:47+00:00", "pct": 3})) == []
    assert summary(SAMPLE, dict(SAMPLE, now="тайный текст")) == ['+ now\t"тайный текст"']          # text is never a stamp


def test_records_renamed_one_time_are_one_line_checked_equal() -> None:
    old = {"events": [{"id": f"m-{i}", "x": f"веха {i}"} for i in range(3)]}
    new = {"events": [{"id": f"m-M-{i + 1}", "x": f"веха {i}"} for i in range(3)]}
    assert summary(old, new) == ["= events: 3 записей под новыми ключами (что в них поменялось — строками «~» выше); "
                                 "напр. m-0 → m-M-1"]
    new["events"][1]["x"] = "другое"                                     # changed while renamed: not a rename
    assert any(x.startswith("+ events[m-M-2]") for x in summary(old, new))


def test_the_summary_covers_every_record_of_the_new_data() -> None:
    """Old snapshot plus the summary is the new one; drop any change and it is not (the guard export runs)."""
    rng = random.Random(3)
    base = records.lines(SAMPLE)
    for _ in range(200):
        d = json.loads(json.dumps(SAMPLE))
        k = rng.choice([k for k in d if k not in ("now",)])
        d[k] = {"новое": rng.random()} if rng.random() < .5 else [rng.random(), {"id": "z", "v": rng.random()}]
        new = records.lines(d)
        ch = records.changes(base, new)
        assert records.rebuild(new) == d and records.covers(base, ch, new) and ch
        for i in range(len(ch)):
            assert not records.covers(base, ch[:i] + ch[i + 1:], new)


def test_a_record_under_a_new_key_with_one_new_field_is_a_rename_and_that_field() -> None:
    old = ["events#0\t" + records._dump({"id": "d-D-1", "x": "запрет"})]               # the positional key of before
    new = records.lines({"events": [{"id": "d-D-1", "x": "запрет", "gone": {"kind": "expired", "at": 5}}]})
    ch = records.changes(old, new)
    assert records.covers(old, ch, new)
    assert records.render(ch) == ['~ events[d-D-1].gone: (нет) → {"at":5,"kind":"expired"}',
                                  "= events: 1 записей под новыми ключами (что в них поменялось — строками «~» выше); "
                                  "напр. events#0 → d-D-1"]


def test_nested_changes_name_the_leaf_and_a_list_only_its_changed_elements() -> None:
    old = {"agents": [{"id": "x", "task": {"elapsed": 1, "est": 9}, "steps": [1, 2], "items": [{"id": "S-1", "a": 1}, 7]}]}
    new = {"agents": [{"id": "x", "task": {"elapsed": 2, "est": 9}, "steps": [0, 1, 2], "items": [{"id": "S-1", "a": 2}]}]}
    out = summary(old, new)
    assert out[:2] == ["~ agents[x].items[S-1].a: 1 → 2", "~ agents[x].items: − " + records._key(7)]
    assert out[2:] == ["~ agents[x].steps: + 0", "~ agents[x].task.elapsed: 1 → 2"]
