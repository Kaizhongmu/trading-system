"""Static anonymous screen controls. No provider calls, URLs opened or raw data persisted."""
from dataclasses import fields, replace
import pickle
from unittest import TestCase

from trading_system.ax_fields import CardTable, Span
from trading_system.ax_inventory import AuditTable, _inventory
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .test_ax_cards import A, B, FIRST, OPTIONS, PIN, TABLE, URL, VIEW
else:
    from test_ax_cards import A, B, FIRST, OPTIONS, PIN, TABLE, URL, VIEW


REQUEST = ScreenRequest(FIRST, PIN.batch_ref, "search")
PERMISSION = replace(REQUEST, plan=replace(FIRST))
AUDIT = AuditTable(**OPTIONS)
LEFT, RIGHT = PIN.elements
SPAN = Span("missing", (0, 1), (1, 2))


def inspect(**changes):
    args = dict(request=REQUEST, approved=PERMISSION, view=VIEW, capture_ref=PIN.capture_ref,
                pin=PIN, nodes=(A, B), table=AUDIT)
    return _inventory(**(args | changes))


class Trap:
    def fail(*args):
        raise AssertionError("Called an input")

    __call__ = __len__ = __iter__ = __bool__ = __hash__ = __eq__ = __repr__ = fail


class Inventory(TestCase):
    def reject(self, **changes):
        with self.assertRaisesRegex(ValueError, "^[A-Z_]+$"):
            inspect(**changes)

    def test_both_table_types_give_the_original_order_and_immutable_local_maps(self):
        checked, static = inspect(table=TABLE), inspect()
        self.assertEqual(checked, static)
        self.assertEqual(checked.rows, ((A, LEFT), (B, RIGHT)))
        self.assertEqual((checked.publishers[A.publisher], checked.links[URL]), ("p", "r"))
        self.assertEqual((checked.share, checked.save), (frozenset({"post"}), frozenset({"keep"})))
        for value in (checked, static):
            for mapping in (value.links, value.publishers):
                with self.assertRaises(TypeError):
                    mapping["x"] = "y"
            with self.assertRaises(TypeError):
                pickle.dumps(value)
        for marker in (URL, A.title, PIN.batch_ref):
            self.assertNotIn(marker, repr(AUDIT) + repr(static))

    def test_empty_maps_are_diagnostic_only_no_placeholder_required(self):
        for column in (dict(links=()), dict(publishers=()), dict(links=(), publishers=())):
            audit = inspect(table=replace(AUDIT, **column))
            for name in column:
                self.assertEqual(dict(getattr(audit, name)), {})
            with self.assertRaisesRegex(ValueError, "AX_FIELD_TABLE"):
                CardTable(**(OPTIONS | column))
        for change in (dict(batch_ref="other"), dict(state_ref="other"),
                       dict(links=(("", "x"),)), dict(links=((URL, " "),)),
                       dict(links=(("https://apple.news/", "x"),)), dict(links=AUDIT.links * 2),
                       dict(publishers=(("X", "a"), ("X", "b"))), dict(publishers=[]),
                       dict(share_actions=()), dict(save_actions=AUDIT.share_actions)):
            self.reject(table=replace(AUDIT, **change))
        self.reject(table=CardTable(**dict(OPTIONS, state_ref="other")))

    def test_permissions_cover_request_origin_action_and_the_whole_results_surface(self):
        self.reject(approved=REQUEST)
        for key in ("origin", "state_ref", "window_ref", "tab_ref", "publisher", "query"):
            other = replace(FIRST, **{key: "other"})
            self.reject(approved=replace(PERMISSION, plan=other))
        self.reject(approved=replace(PERMISSION, action="rescan"))
        self.reject(approved=replace(PERMISSION, shared_ref="shared"))
        for row in (replace(REQUEST, action="rescan"), replace(REQUEST, shared_ref="shared")):
            self.assertEqual(inspect(request=row, approved=replace(row)), inspect())
        for row in (replace(REQUEST, action="scroll", after="old"),
                    replace(REQUEST, shared_ref=VIEW.screen_ref), replace(REQUEST, batch_ref="other")):
            self.reject(request=row, approved=replace(row))
        self.reject(capture_ref="other")
        for key in PIN._fields[:8]:
            self.reject(pin=PIN._replace(**{key: "other"}))
        for field in fields(VIEW):
            value = getattr(VIEW, field.name)
            self.reject(view=replace(VIEW, **{field.name: int(value) if type(value) is bool else "other"}))

    def test_invalid_last_position_or_ambiguous_order_discards_the_whole_screen(self):
        for nodes in ((), (A,), (A, B, A), [A, B], (A, A), (B, A), (A, tuple(B))):
            self.reject(nodes=nodes)
        self.reject(nodes=(A, A), pin=PIN._replace(elements=(LEFT, LEFT)))
        self.reject(nodes=(), pin=PIN._replace(total=0, elements=()))
        self.reject(nodes=(A,), pin=PIN._replace(total=True, elements=(LEFT,)))
        for elements in ((), [LEFT, RIGHT], (LEFT, tuple(RIGHT)), (RIGHT, LEFT)):
            self.reject(pin=PIN._replace(elements=elements))

    def test_ill_typed_parts_reject_but_missing_or_conflicting_content_stays_local(self):
        node = B._replace(in_sidebar=True, url=None, actions=(), title=None, description=" ")
        slot = RIGHT._replace(span=SPAN._replace(title=(-1, 4)), edition=("", "", "", ""))
        result = inspect(nodes=(A, node), pin=PIN._replace(elements=(LEFT, slot)))
        self.assertEqual(result.rows[-1], (node, slot))
        for node in (B._replace(in_sidebar=1), B._replace(actions=["post"]),
                     B._replace(actions=("post", None)), B._replace(url=b""), B._replace(title=0)):
            self.reject(nodes=(A, node))
        for span in (tuple(SPAN), SPAN._replace(title=(True, 2)), SPAN._replace(publisher=[0, 1]),
                     SPAN._replace(text_sha256=None), SPAN._replace(title=(1, 2, 3))):
            self.reject(pin=PIN._replace(elements=(LEFT, RIGHT._replace(span=span))))
        for edition in ((), RIGHT.edition[:3], (*RIGHT.edition[:3], None), list(RIGHT.edition)):
            self.reject(pin=PIN._replace(elements=(LEFT, RIGHT._replace(edition=edition))))

    def test_reject_added_and_missing_attributes_and_invalid_tuple_layouts(self):
        for key, original in (("approved", PERMISSION), ("view", VIEW), ("table", AUDIT)):
            for extra in (True, False):
                row = replace(original)
                if extra:
                    vars(row)["extra"] = "x"
                else:
                    vars(row).popitem()
                self.reject(**{key: row})
        for original in (PIN, B, RIGHT, SPAN):
            for items in ((), (*original, "extra")):
                wrong = tuple.__new__(type(original), items)
                if original is PIN:
                    self.reject(pin=wrong)
                elif original is B:
                    self.reject(nodes=(A, wrong))
                else:
                    slot = wrong if original is RIGHT else RIGHT._replace(span=wrong)
                    self.reject(pin=PIN._replace(elements=(LEFT, slot)))

    def test_untrusted_input_is_never_iterated_compared_or_called(self):
        trap = Trap()
        for key in ("request", "approved", "view", "capture_ref", "pin", "nodes", "table"):
            self.reject(**{key: trap})
        for key, original in (("request", REQUEST), ("approved", PERMISSION), ("view", VIEW),
                              ("plan", FIRST), ("table", AUDIT)):
            for field in fields(original):
                row = replace(original)
                vars(row)[field.name] = trap
                if key == "plan":
                    entry = replace(PERMISSION)
                    vars(entry)["plan"] = row
                    self.reject(approved=entry)
                else:
                    self.reject(**{key: row})
        for key in PIN._fields:
            self.reject(pin=PIN._replace(**{key: trap}))
        for key in B._fields:
            self.reject(nodes=(A, B._replace(**{key: trap})))
        for slot in (trap, RIGHT._replace(element_ref=trap), RIGHT._replace(span=trap),
                     RIGHT._replace(span=SPAN._replace(publisher=(trap, 1))),
                     RIGHT._replace(edition=(*RIGHT.edition[:3], trap))):
            self.reject(pin=PIN._replace(elements=(LEFT, slot)))
        self.reject(nodes=(A, B._replace(actions=(trap,))))
        self.reject(table=replace(AUDIT, links=((URL, trap),)))

    def test_sparse_header_cannot_invoke_a_key_comparison_during_snapshot(self):
        calls = []

        class Collision:
            def __hash__(self):
                return 23

            def __eq__(self, other):
                calls.append(1)
                return self is other

        table = replace(AUDIT)
        data = vars(table)
        data[Collision()] = data[Collision()] = None
        for i in range(100):
            data[str(i)] = None
        for i in range(100):
            del data[str(i)]
        calls.clear()
        self.reject(table=table)
        self.assertEqual(calls, [])

    def test_string_subclasses_do_not_supply_keys_identifiers_or_content(self):
        calls = []

        class Label(str):
            def __hash__(self):
                calls.append("hash")
                return str.__hash__(self)

            def __eq__(self, other):
                calls.append("compare")
                return str.__eq__(self, other)

            def strip(self):
                calls.append("strip")
                return str.strip(self)

        table = replace(AUDIT)
        data = vars(table)
        data[Label("batch_ref")] = data.pop("batch_ref")
        cases = (dict(table=table), dict(capture_ref=Label(PIN.capture_ref)),
                 dict(view=replace(VIEW, query=Label(VIEW.query))),
                 dict(table=replace(AUDIT, links=((Label(URL), "r"),))),
                 dict(nodes=(A, B._replace(element_ref=Label(B.element_ref)))),
                 dict(nodes=(A, B._replace(title=Label(B.title)))))
        calls.clear()
        for case in cases:
            self.reject(**case)
        self.assertEqual(calls, [])
