"""Anonymous inputs for the original sheet and the sealed-row handoff. No real drafts."""
from copy import copy as shallow_copy
from dataclasses import fields, replace
from unittest import TestCase

if __package__:
    from . import test_editorial as base
    from . import test_publisher_review as pub
else:
    import test_editorial as base
    import test_publisher_review as pub


def _called(*args, **kwargs):
    raise AssertionError("Input method called")


class _Trap:
    __eq__ = __hash__ = __bool__ = __iter__ = __repr__ = _called


class _Key(str):
    __hash__ = str.__hash__  # Allow insertion into the untrusted input.
    __eq__ = __ne__ = strip = encode = _called


class _Map(dict):
    get = items = keys = values = __iter__ = __getitem__ = _called


class _Meta(type):
    __eq__ = _called


class _List(list, metaclass=_Meta):
    __len__ = __iter__ = _called


def _sparse(data):
    """Copying a sparse dict before inspecting its keys can call equality."""
    class Collision:
        def __hash__(self):
            return 23

        def __eq__(self, other):
            if ready:
                _called()
            return self is other

    ready = False
    data[Collision()] = data[Collision()] = None
    for i in range(100):
        data[i] = None
    for i in range(100):
        del data[i]
    ready = True
    return data


def _changed(item, key, value):
    copy = replace(item)
    vars(copy)[key] = value
    return copy


def _malformed(item):
    for field in fields(item):
        yield _changed(item, field.name, _Trap())
    yield _changed(item, "extra", "unrequested")
    copy = replace(item)
    del vars(copy)[fields(item)[-1].name]  # Even when a class default hides the deletion.
    yield copy
    copy = replace(item)
    object.__setattr__(copy, "__dict__", _Map(vars(copy)))
    yield copy
    copy = replace(item)
    key = fields(item)[0].name
    vars(copy)[_Key(key)] = vars(copy).pop(key)
    yield copy
    copy = replace(item)
    _sparse(vars(copy))
    yield copy


def _wrong_keys(source=base.SOURCE):
    record, article = source.key
    yield _Map({source.key: base.RAW})
    yield _sparse({source.key: base.RAW})
    for key in ((_Key(record), article), (record, _Key(article)), record, (record,),
                (record, article, "extra"), (" ", article), (record, "\ud800"), (0, article)):
        yield {key: base.RAW}


def _pick(row):
    from trading_system.editorial import RowPick
    return RowPick(row.position, row.source.record_ref, row.source.article_ref,
                   row.method_ref, row.permission_ref, row.fields, row.title_exemption_ref)


class EditorialInputs(TestCase):
    def setUp(self):
        control = base.Editorial()
        control.setUp()
        self.batch = control.batch
        self.options = dict(approved=[replace(base.REQ, source=replace(base.SOURCE),
                                              target=replace(base.WEB))],
                            originals=control.raw, as_of=base.T[3])

    def reject(self, call, *args, **kwargs):
        with self.assertRaisesRegex(ValueError, "^[A-Z_]+$"):
            call(*args, **kwargs)

    def sheet(self, rows, **changes):
        return self.batch.editorial_work(rows, **(self.options | changes))

    def route(self, picks, **changes):
        options = dict(self.options, materials=(replace(base.SOURCE),))
        return self.batch.editorial_from_rows(picks, **(options | changes))

    def test_both_full_sheets_check_keys_before_accessing_nested_attributes(self):
        for name in (None, "target", "source"):
            if name:
                missing = replace(base.REQ)
                del vars(missing)[name]
                self.reject(self.sheet, [base.REQ], approved=[missing])
            original = getattr(base.REQ, name) if name else base.REQ
            for invalid in _malformed(original):
                bad = _changed(base.REQ, name, invalid) if name else invalid
                self.reject(self.sheet, [bad])
                self.reject(self.sheet, [base.REQ], approved=[bad])

    def test_sheet_identity_and_container_checks_precede_iteration(self):
        rows = [base.REQ]
        self.reject(self.sheet, rows, approved=rows)
        self.reject(self.sheet, _List(rows))
        self.reject(self.sheet, rows, approved=_List(rows))
        self.reject(self.sheet, rows, as_of=_Trap())

    def test_malformed_unicode_never_reaches_task_serialization(self):
        for bad in (_changed(base.REQ, "method_ref", "x\ud800"),
                    _changed(base.REQ, "permission_ref", "\udfff"),
                    _changed(base.REQ, "source", _changed(base.SOURCE, "title", "x\ud800"))):
            self.reject(self.sheet, [bad], approved=[shallow_copy(bad)])

    def test_original_keys_at_preparation_review_and_draft_recheck(self):
        work = self.sheet([base.REQ])
        replies, signatures = base.answers(work)
        opts = dict(approvals=signatures, as_of=base.T[6])
        result = work.review(replies, originals=self.options["originals"], **opts)
        for originals in _wrong_keys():
            self.reject(self.sheet, [base.REQ], originals=originals)
            self.reject(work.review, replies, originals=originals, **opts)
            self.reject(result.check_drafts, [None], approvals=[None], originals=originals,
                        history={}, content_cutoff=base.T[3], registration_cutoff=base.T[6],
                        frozen_at=base.T[7])

    def test_pick_material_and_independent_approval_receive_the_same_checks(self):
        pick = _pick(base.REQ)
        for bad in _malformed(pick):
            self.reject(self.route, [bad])
        for bad in _malformed(base.SOURCE):
            self.reject(self.route, (pick,), materials=[bad])
        for bad in _malformed(base.REQ):
            self.reject(self.route, [pick], approved=(bad,))
        for originals in _wrong_keys():
            self.reject(self.route, [pick], originals=originals)
        self.reject(self.route, [_changed(pick, "fields", (_Trap(),))])
        self.reject(self.route, [_changed(pick, "row", False)])
        self.reject(self.route, [_changed(pick, "article_ref", "\ud800")])
        self.reject(self.route, [_changed(pick, "method_ref", " ")])

    def test_row_tables_are_native_distinct_and_never_consume_a_provider(self):
        picks = [_pick(base.REQ)]
        self.reject(self.route, picks, approved=picks)
        stream = iter(picks)
        for bad in (_List(picks), _Trap(), (), stream):
            self.reject(self.route, bad)
            self.reject(self.route, picks, materials=bad)
            self.reject(self.route, picks, approved=bad)
        self.assertIs(next(stream), picks[0])

    def test_publisher_ledger_refuses_bad_inputs_without_changing_the_closed_batch(self):
        operator = pub.Publishers()
        operator.setUp()
        book = operator.runbook(names=("p0",))
        operator.complete(book, 0)
        _, ledger = book.finish()
        before = ledger.accounting(), list(operator.samples)
        row = pub.material(0)
        picks = [_pick(row)]
        opts = dict(approved=[pub.material(0)], materials=[replace(row.source)],
                    originals={row.source.key: base.RAW}, as_of=row.as_of)
        for bad in _wrong_keys(row.source):
            self.reject(ledger.editorial_from_rows, picks, **dict(opts, originals=bad))
        for bad in _malformed(row.target):
            approval = _changed(row, "target", bad)
            self.reject(ledger.editorial_from_rows, picks, **dict(opts, approved=[approval]))
        self.assertEqual(len(ledger.editorial_from_rows(picks, **opts).tasks), 3)
        self.assertEqual(before, (ledger.accounting(), operator.samples))

    def test_native_unicode_and_distinct_equal_inputs_preserve_the_existing_plan(self):
        source = replace(base.SOURCE, title="匿名 🧭", article_ref="稿🌱")
        row = replace(base.REQ, source=source, method_ref="方法🧩", permission_ref="核定")
        permission = replace(row, source=replace(source), target=replace(row.target))
        opts = dict(approved=(permission,), originals={source.key: base.RAW})
        expected = self.sheet([row], **opts)
        for materials in ([replace(source)], (replace(source),)):
            routed = self.route([_pick(row)], materials=materials, **opts)
            self.assertEqual(routed.tasks, expected.tasks)
            self.assertEqual(routed.summary(), expected.summary())
            self.assertEqual(len(routed.tasks), 3)
            self.assertNotIn(source.article_ref, repr(_pick(row)))
