"""The plain questions asked at every task and every acceptance: which are still unanswered. Pure."""

from __future__ import annotations

from collections.abc import Sequence

from state_model import Answer, Question, Stage


def active(qs: Sequence[Question], stage: Stage) -> list[Question]:
    return [q for q in qs if q.stage == stage and q.retired is None and q.covered_by is None]


def missing(qs: Sequence[Question], stage: Stage, answers: Sequence[Answer]) -> list[str]:
    """Ids of this stage's questions with neither an answer nor «does not apply, because…»."""
    given = {a.q for a in answers}
    return [q.id for q in active(qs, stage) if q.id not in given and not q.rounds_only]


def unanswered_for_report(qs: Sequence[Question], answers: Sequence[Answer]) -> list[str]:
    """Questions a report cannot be accepted without: answered for real, «does not apply» is not enough."""
    real = {a.q for a in answers if a.na is None}
    return [q.id for q in qs if q.report and q.retired is None and q.id not in real]


def render(qs: Sequence[Question]) -> str:
    out = ["# Простые вопросы к каждой задаче", "",
           "Выгрузка из инструмента учёта (ctl.py); пишется сама, руками не править. Диспетчер задаёт их при постановке задачи "
           "и при приёмке; знай ответы заранее.", ""]
    for stage, title in (("set", "При постановке задачи"), ("accept", "При приёмке")):
        out += [f"## {title}", ""]
        for q in qs:
            if q.stage == stage and q.retired is None:
                note = {"estimate": " (это оценка срока)", "slow_spots": " (это медленные места)"}.get(q.covered_by or "", "")
                marks = [m for m, on in (("без ответа отчёт не принимается", q.report),
                                         ("«не применимо» не принимается", q.no_na),
                                         ("у отчёта отвечает проверка глазами пользователя", q.by_hamster),
                                         ("задаётся и по ходу задачи", q.during),
                                         ("диспетчер отвечает на него при каждом своём решении", q.decide),
                                         ("только в кругах", q.rounds_only)) if on]
                out.append(f"- {q.id}. {q.text}{note}" + (" — " + "; ".join(marks) if marks else ""))
        out.append("")
    return "\n".join(out)
