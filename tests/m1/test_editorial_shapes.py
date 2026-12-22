"""Reject malformed local records before accessing fields or signing a body."""
from dataclasses import replace
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.editorial import FieldTask
from trading_system.editorial_review import Answer, Approval, Body, _index, _valid, answer_digest

if __package__:
    from . import test_editorial as base
    from .test_editorial_inputs import _Key, _List, _Map, _Trap, _sparse
else:
    import test_editorial as base
    from test_editorial_inputs import _Key, _List, _Map, _Trap, _sparse


def _wrong_length(item):
    for n in range(3):
        yield tuple.__new__(type(item), item[:n])
    yield tuple.__new__(type(item), (*item, "unrequested"))


def _wrong_record(item):
    for field in vars(item):
        copy = replace(item)
        del vars(copy)[field]
        yield copy
    copy = replace(item)
    vars(copy)["extra"] = _Trap()
    yield copy
    copy = replace(item)
    vars(copy)[_Key("task")] = vars(copy).pop("task")
    yield copy
    copy = replace(item)
    _sparse(vars(copy))
    yield copy
    copy = replace(item)
    object.__setattr__(copy, "__dict__", _Map(vars(copy)))
    yield copy


class EditorialShapes(TestCase):
    def setUp(self):
        self.flow = base.Editorial()
        self.flow.setUp()
        self.work = self.flow.plan()
        self.answers, self.checks = base.answers(self.work)
        self.answer, self.check = self.answers[-1], self.checks[-1]
        self.live = {id(task) for task in self.work.tasks}

    def gap(self, answer, approval, reason):
        replies = self.answers[:-1] + [answer]
        checks = self.checks[:-1] + ([] if approval is None else [approval])
        out = self.flow.review(self.work, replies, checks).for_request(0)
        self.assertEqual(out["gaps"], {"body": reason})
        self.assertEqual(set(out["values"]), {"translated_title", "domains"})
        self.assertFalse(out["registered"] or out["delivered"])

    def test_truncated_or_extended_named_tuple_is_not_a_body(self):
        for value in _wrong_length(self.answer.value):
            with self.subTest(length=len(value)):
                self.assertFalse(_valid("body", value))
                bad = replace(self.answer, value=value)
                with self.assertRaisesRegex(ValueError, "EDITORIAL_ANSWER"):
                    answer_digest(bad)
                self.gap(bad, self.check, "INVALID_FIELD")
                self.gap(bad, None, "INVALID_FIELD")
                unavailable = self.flow.review(
                    self.work, self.answers[:-1] + [bad], self.checks, originals={})
                self.assertEqual(unavailable.summary()["gaps"], {"NO_ORIGINAL": 3})

    def test_task_shape_precedes_field_lookup_hashing_and_comparison(self):
        task = self.answer.task
        self.assertFalse(_valid(_Key("body"), self.answer.value))
        invalid = [
            *_wrong_length(task),
            *(task._replace(field=f) for f in (_Trap(), _Key("body"), "other", "\ud800")),
            *(task._replace(positions=p) for p in
              ((), [], (True,), (-1,), (1, 1), (2, 1), (_Trap(),), _List([0]), (10**5000,))),
            *(task._replace(scope_sha256=h) for h in
              (_Trap(), _Key("a" * 64), "F" * 64, "g" * 64, "a" * 63, "a" * 64 + "\n")),
        ]
        for i, bad in enumerate(invalid):
            with self.subTest(case=i):
                with self.assertRaisesRegex(ValueError, "EDITORIAL_ANSWER"):
                    answer_digest(replace(self.answer, task=bad))
                for item in (self.answer, self.check):
                    with self.assertRaisesRegex(ValueError, "EDITORIAL_TASK"):
                        _index([replace(item, task=bad)], type(item), {id(bad)})

    def test_exact_records_and_native_tables_only(self):
        for item in (self.answer, self.check):
            for bad in _wrong_record(item):
                with self.assertRaises(ValueError):
                    _index([bad], type(item), self.live)
                if type(item) is Answer:
                    with self.assertRaises(ValueError):
                        answer_digest(bad)
            for invalid in (_List([item]), _Trap(), iter([item])):
                with self.assertRaisesRegex(ValueError, "EDITORIAL_OUTPUT"):
                    _index(invalid, type(item), self.live)
            other = FieldTask(*item.task)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_TASK"):
                _index([replace(item, task=other)], type(item), self.live)

    def test_bad_payloads_and_review_metadata_remain_field_local(self):
        for value in (_Trap(), Body("z", (_Trap(),), ()), Body("z", (), (("k", _Key("o")),)),
                      Body("z", ("\ud800",), ()), Body("z", (), (("k", "o", _Trap()),))):
            bad = replace(self.answer, value=value)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_ANSWER"):
                answer_digest(bad)
            self.gap(bad, self.check, "INVALID_FIELD")
        for invalid in (_Trap(), _Key(base.T[4]), "\udfff"):
            bad = replace(self.answer, completed_at=invalid)
            with self.assertRaisesRegex(ValueError, "EDITORIAL_ANSWER"):
                answer_digest(bad)
            self.gap(bad, self.check, "REVIEW_CLOCK")
            for field in ("answer_sha256", "review_ref", "reviewed_at"):
                self.gap(self.answer, replace(self.check, **{field: invalid}), "INVALID_REVIEW")
        self.gap(self.answer, replace(self.check, answer_sha256="x"), "REVIEW_MISMATCH")
        self.gap(self.answer, replace(self.check, reviewed_at="x"), "REVIEW_CLOCK")

    def test_content_pin_unchanged_and_outer_records_copied(self):
        value = Body("甲 🧭", ("乙",), (("丙", "丁"),))
        answer = replace(self.answer, value=value)
        pin = digest(canonical([answer.task, answer.completed_at, value]))
        self.assertEqual(answer_digest(answer), pin)
        approval = replace(self.check, answer_sha256=pin)
        for item, kind, field in ((answer, Answer, "value"), (approval, Approval, "review_ref")):
            saved = _index((item,), kind, self.live)[item.task]
            self.assertIs(type(saved), kind)
            self.assertIs(saved.task, item.task)
            self.assertEqual(saved, item)
            expected = getattr(item, field)
            vars(item)[field] = _Trap()
            self.assertEqual(getattr(saved, field), expected)
