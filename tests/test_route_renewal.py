from copy import deepcopy
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from stepfree_paths.contracts import AccessSegmentReader, Rejected
from stepfree_paths.portal import AccessSegmentDesk

AT = 1796100000

SETTINGS = {
    'campus_coverage': ['main'], 'campus_default': 'main', 'maximum_slope_pct': 7,
    'minimum_coverage': 0.0, 'recall_limit': 100, 'travel_mps': 0.9, 'visit_duration': 300,
    'plan_detour_sources': ['field-log'], 'plan_detour_stations': ['stepfree_paths-office'],
    'waypoint_aliases': {},
    'navigate_handoff_directory': {
        'default': {'team': 'Campus Accessibility', 'action': 'Review the held records before proceeding.'},
    },
}


def make_edge(edge_id, start, end, distance, slope=3.0, state='open'):
    return {
        'id': edge_id, 'start': start, 'end': end, 'two_way': True, 'distance': distance,
        'segment_name': edge_id, 'segment_state': state, 'stairs': False, 'slope_pct': slope,
        'slope_grade_pct': 5.0, 'clear_cm': 120, 'crossing_lux': 100.0, 'surface_width_cm': 140.0,
        'signal_delay_seconds': 30.0, 'area': 'main', 'orientation_audited': True,
        'access_segment_live_from': 1796013600, 'access_segment_live_until': 1796121600,
        'windows': [[1796096400, 1796110800]], 'blackouts': [],
        'plan_detour_batch': 'b1', 'plan_detour_updated_at': 1796099900,
        'facility_sector': 'field-log', 'ramp_surface': 'stepfree_paths-office',
        'access_segment_terms': ['a > c'], 'access_segment_facets': ['accessible'],
    }


# a --e1--> b --e3--> d --e4--> c （首选主线，三段，85m）
#            b --e2--> c （封闭 e3 后的短绕行，120m）
# a --e5--> c （远距离备选，500m）
EDGES = [make_edge('e1', 'a', 'b', 40), make_edge('e3', 'b', 'd', 20),
         make_edge('e4', 'd', 'c', 25), make_edge('e2', 'b', 'c', 120),
         make_edge('e5', 'a', 'c', 500)]


class RenewalCase:
    def __init__(self):
        self.directory = TemporaryDirectory()
        self.path = Path(self.directory.name) / 'renewal.sqlite'
        self.portal = AccessSegmentDesk(self.path)
        self.reader = AccessSegmentReader('renewal-reader', ('public',))
        self.request = {'at': AT, 'limit': 6, 'options': {'campus': 'main'}, 'query': 'a > c'}
        self.portal.leg_registry.publish(
            {'base': 0, 'operation_id': 'seed-catalog', 'settings': deepcopy(SETTINGS),
             'upsert': deepcopy(EDGES)})

    def cleanup(self):
        self.directory.cleanup()

    def search(self, body):
        return self.portal.search(body, self.reader)

    def original(self, request_id='original-sheet'):
        return self.search(dict(self.request) | {'request_id': request_id})

    def renewal_body(self, route, reached, request_id, previous='original-sheet'):
        return dict(self.request) | {
            'request_id': request_id, 'previous': previous,
            'options': {'campus': 'main', 'renewal': {'route': route, 'reached_at': reached}},
        }

    def renew(self, route, reached, request_id='renewal-sheet', previous='original-sheet'):
        return self.search(self.renewal_body(route, reached, request_id, previous))

    def close(self, edge_id, operation_id, base=None):
        row = deepcopy(next(edge for edge in EDGES if edge['id'] == edge_id))
        row['segment_state'] = 'closed'
        base = self.portal.leg_registry.current_leg() if base is None else base
        return self.portal.leg_registry.publish(
            {'base': base, 'operation_id': operation_id, 'upsert': [row]})

    def catalog_ids(self):
        snapshot = self.portal.leg_registry.leg_snapshot()
        return {record['id'] for record in snapshot.access_segment_records}

    def rollback(self, to, operation_id):
        head = self.portal.leg_registry.current_leg()
        return self.portal.leg_registry.rollback(
            {'base': head, 'operation_id': operation_id, 'to': to})


class TestRouteRenewal(unittest.TestCase):
    def setUp(self):
        self.harness = RenewalCase()
        self.addCleanup(self.harness.cleanup)
        self.case = self.harness

    def test_renewal_reissues_a_sheet_to_the_original_end(self):
        original = self.case.original()
        top = original['items'][0]
        self.assertEqual(top['accessible_route'], 'e1->e3->e4')
        renewed = self.case.renew(top['accessible_route'], 'b')
        self.assertEqual(renewed['state'], 'detour-found')
        block = renewed['renewal_withdrawal']
        self.assertEqual(block['reached_at'], 'b')
        self.assertEqual(block['original_end'], 'c')
        self.assertTrue(block['handoff_at_original_gate'])
        self.assertFalse(block['handoff_rebook_required'])
        self.assertFalse(block['closure_detour'])
        # 续签只保留余程：从 b 出发，到原终点 c。
        self.assertEqual(renewed['items'][0]['segments'][0]['from'], 'b')
        self.assertEqual(renewed['items'][0]['segments'][-1]['to'], 'c')

    def test_walked_distance_is_kept_from_the_original_sheet(self):
        original = self.case.original()
        top = original['items'][0]
        renewed = self.case.renew(top['accessible_route'], 'b')
        block = renewed['renewal_withdrawal']
        # 已走里程照原单记：e1 的 40 米，不重新测量。
        self.assertEqual(block['walked_m'], 40)
        self.assertEqual(block['parent_remaining_m'], top['walk_m'] - 40)

    def test_walked_segments_are_permanently_withdrawn(self):
        original = self.case.original()
        top = original['items'][0]
        renewed = self.case.renew(top['accessible_route'], 'b')
        withdrawal_revision = renewed['renewal_withdrawal']['withdrawal_revision']
        self.assertEqual(renewed['renewal_withdrawal']['withdrawn_segments'], ['e1'])
        self.assertNotIn('e1', self.case.catalog_ids())
        # 回滚到续签前的发布版，已走路段仍然不在目录里（ban 不可由回滚恢复）。
        self.case.rollback(1, 'restore-before-renewal')
        self.assertNotIn('e1', self.case.catalog_ids())
        self.assertEqual(self.case.portal.leg_registry.current_leg(), withdrawal_revision + 1)

    def test_reported_point_off_the_selected_route_is_returned(self):
        self.case.original()
        with self.assertRaises(Rejected) as complaint:
            self.case.renew('e1->e3->e4', 'x')
        self.assertEqual(complaint.exception.code, 'renewal-location-unknown')
        self.assertEqual(complaint.exception.status, 422)

    def test_unknown_route_on_parent_sheet_is_returned(self):
        self.case.original()
        with self.assertRaises(Rejected) as complaint:
            self.case.renew('e9->e3', 'b')
        self.assertEqual(complaint.exception.code, 'renewal-route-unknown')

    def test_renewal_requires_a_persisted_parent_sheet(self):
        body = self.case.renewal_body('e1->e3->e4', 'b', 'orphan', previous='missing-sheet')
        with self.assertRaises(Rejected) as complaint:
            self.case.search(body)
        self.assertEqual(complaint.exception.code, 'renewal-parent-missing')
        self.assertEqual(complaint.exception.status, 409)

    def test_renewing_from_the_final_node_has_nothing_remaining(self):
        self.case.original()
        with self.assertRaises(Rejected) as complaint:
            self.case.renew('e1->e3->e4', 'c')
        self.assertEqual(complaint.exception.code, 'renewal-nothing-remaining')

    def test_renewing_a_fallback_sheet_without_routes_is_refused(self):
        # 封死全部边，原单退化为 contact-campus-access（无路线可续）。
        for edge_id in ('e1', 'e2', 'e3', 'e4', 'e5'):
            self.case.close(edge_id, f'close-{edge_id}')
        fallback = self.case.original(request_id='empty-sheet')
        self.assertEqual(fallback['state'], 'contact-campus-access')
        self.assertEqual(fallback['items'], [])
        with self.assertRaises(Rejected) as complaint:
            self.case.renew('e1->e3->e4', 'b', request_id='renew-empty', previous='empty-sheet')
        self.assertEqual(complaint.exception.code, 'renewal-sheet-empty')

    def test_closed_segment_is_bypassed_and_route_rejoins_original_gate(self):
        original = self.case.original()
        top = original['items'][0]
        # 通行规则更新：首选余程边 e3（b->d）封路，余程改走短绕行 e2（b->c）。
        self.case.close('e3', 'close-b-d')
        renewed = self.case.renew(top['accessible_route'], 'b', request_id='detour-sheet')
        self.assertEqual(renewed['state'], 'detour-found')
        block = renewed['renewal_withdrawal']
        self.assertTrue(block['closure_detour'])
        # 绕开封闭段后接回旧路，仍到原终点 c，接应人在原门口等。
        self.assertEqual(renewed['items'][0]['segments'][-1]['to'], 'c')
        self.assertEqual(renewed['items'][0]['accessible_route'], 'e2')
        self.assertTrue(block['handoff_at_original_gate'])
        self.assertFalse(block['handoff_rebook_required'])

    def test_unreachable_original_end_requires_rebooking_the_handoff(self):
        original = self.case.original()
        top = original['items'][0]
        self.case.close('e3', 'close-b-d')
        self.case.close('e2', 'close-b-c')
        self.case.close('e4', 'close-d-c')
        renewed = self.case.renew(top['accessible_route'], 'b', request_id='stranded-sheet')
        # 余程无法接回原终点：给人工接应，并要求另约接应点。
        self.assertEqual(renewed['state'], 'contact-campus-access')
        self.assertEqual(renewed['items'], [])
        self.assertIn('renewal-no-route-to-original-end', renewed['reasons'])
        self.assertIn('handoff', renewed)
        block = renewed['renewal_withdrawal']
        self.assertTrue(block['handoff_rebook_required'])
        self.assertFalse(block['handoff_at_original_gate'])

    def test_shorter_remaining_path_is_flagged_against_parent_mileage(self):
        # 让主线余程变长（e3 拉长到 200），使短绕行 e2（120）比原余程更短。
        long_e3 = deepcopy(make_edge('e3', 'b', 'd', 200))
        self.case.portal.leg_registry.publish(
            {'base': 1, 'operation_id': 'lengthen-main', 'upsert': [long_e3]})
        original = self.case.original(request_id='long-sheet')
        top = next(item for item in original['items'] if item['accessible_route'] == 'e1->e3->e4')
        self.case.close('e3', 'close-long-b-d', base=2)
        renewed = self.case.renew(top['accessible_route'], 'b', request_id='short-detour',
                                  previous='long-sheet')
        block = renewed['renewal_withdrawal']
        self.assertEqual(renewed['items'][0]['accessible_route'], 'e2')
        self.assertTrue(block['shorter_than_parent_remaining'])
        self.assertEqual(block['walked_m'], 40)
        self.assertEqual(block['renewed_remaining_m'], 120.0)
        self.assertEqual(block['parent_remaining_m'], 225.0)

    def test_renewal_is_idempotent_under_the_same_request_id(self):
        self.case.original()
        body = self.case.renewal_body('e1->e3->e4', 'b', 'replayed-renewal')
        first = self.case.search(body)
        second = self.case.search(dict(body))
        self.assertEqual(first, second)

    def test_a_second_renewal_builds_on_the_renewed_sheet(self):
        original = self.case.original()
        first_route = original['items'][0]['accessible_route']
        first = self.case.renew(first_route, 'b', request_id='renew-one')
        self.assertEqual(first['renewal_withdrawal']['withdrawn_segments'], ['e1'])
        # 第一次续签后沿 e3->e4 走到 d，凭续签单再续一张到原终点 c。
        renewed_route = first['items'][0]['accessible_route']
        self.assertEqual(renewed_route, 'e3->e4')
        second = self.case.renew(renewed_route, 'd', request_id='renew-two', previous='renew-one')
        self.assertEqual(second['state'], 'detour-found')
        self.assertEqual(second['renewal_withdrawal']['renewed_from'], 'renew-one')
        self.assertEqual(second['renewal_withdrawal']['withdrawn_segments'], ['e3'])
        self.assertEqual(second['renewal_withdrawal']['walked_m'], 20)
        self.assertEqual(second['items'][0]['segments'][-1]['to'], 'c')
        # 两次已走边 e1、e3 都永久撤下。
        catalog = self.case.catalog_ids()
        self.assertNotIn('e1', catalog)
        self.assertNotIn('e3', catalog)
        self.assertIn('e4', catalog)

    def test_renewal_receipt_is_sealed_over_the_withdrawal_block(self):
        self.case.original()
        renewed = self.case.renew('e1->e3->e4', 'b')
        self.assertIn('receipt', renewed)
        # 续签块纳入回执哈希：篡改块内容会改变回执。
        tampered = dict(renewed)
        tampered['renewal_withdrawal'] = dict(renewed['renewal_withdrawal'], walked_m=999)
        from stepfree_paths.contracts import encode
        from hashlib import sha256
        body = {field: value for field, value in tampered.items() if field != 'request_id'}
        self.assertNotEqual(sha256(encode(body).encode()).hexdigest()[:24], renewed['receipt'])


if __name__ == '__main__':
    unittest.main()
