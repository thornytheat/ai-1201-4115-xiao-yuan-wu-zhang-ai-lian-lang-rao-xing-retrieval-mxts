from dataclasses import dataclass
import re

from ..contracts import Rejected, identifier

RENEWAL_OPTION = 'renewal'
RENEWAL_MARKER = 'renewal_withdrawal'
ORIGINAL_END_HANDOFF = 'handoff_at_original_gate'
REBOOK_HANDOFF = 'handoff_rebook_required'
NO_ROUTE_REASON = 'renewal-no-route-to-original-end'
_SEGMENT_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,79}')


def route_identifier(value, label):
    # 路线 key 是段 id 序列，单段时就是段 id，多段时用 -> 连接（见 walkway_graph.matching）。
    if not isinstance(value, str) or not value or len(value) > 240:
        raise Rejected('invalid-renewal-route', f'{label} must be a selected route key')
    if any(_SEGMENT_ID.fullmatch(part) is None for part in value.split('->')):
        raise Rejected('invalid-renewal-route', f'{label} must join stable segment identifiers with ->')
    return value


@dataclass(frozen=True)
class RenewalInstruction:
    """值班员报送的续签三要素：原单（previous）、已选路线、到达点。"""
    route_key: str
    reached_at: str


@dataclass(frozen=True)
class RenewalBookkeeping:
    """续签过程中从原单和当前发布版核对出的事实。"""
    parent_item: dict
    reached_position: int
    walked_segment_ids: tuple[str, ...]
    walked_m: float
    parent_remaining_m: float
    original_end: str
    closure_detour: bool


def read_instruction(options):
    if RENEWAL_OPTION not in options:
        return None
    payload = options[RENEWAL_OPTION]
    if not isinstance(payload, dict):
        raise Rejected('invalid-renewal', 'renewal must be an object carrying route and reached_at')
    unknown = payload.keys() - {'route', 'reached_at'}
    if unknown:
        raise Rejected('invalid-renewal', 'unsupported renewal fields: ' + ', '.join(sorted(unknown)))
    if 'route' not in payload or 'reached_at' not in payload:
        raise Rejected('invalid-renewal', 'renewal requires both route and reached_at')
    return RenewalInstruction(route_identifier(payload['route'], 'renewal.route'),
                              identifier(payload['reached_at'], 'renewal.reached_at'))


def locate_parent(instruction, parent_statement):
    # 原单不存在、或原单本身没有可续的路线，都无法续签。
    if not isinstance(parent_statement, dict):
        raise Rejected('renewal-parent-missing', 'the previous route sheet cannot be found', 409)
    items = parent_statement.get('items')
    if not isinstance(items, list) or not items:
        raise Rejected('renewal-sheet-empty', 'the previous route sheet carried no accessible route')
    chosen = next((item for item in items if item.get('accessible_route') == instruction.route_key), None)
    if chosen is None:
        raise Rejected('renewal-route-unknown', 'the reported route is not on the previous sheet')
    nodes = [leg['from'] for leg in chosen['segments']] + [chosen['segments'][-1]['to']]
    if instruction.reached_at not in nodes:
        # 报的点不在所选路线上，续签退回。
        raise Rejected('renewal-location-unknown', 'the reached point is not on the selected route')
    position = nodes.index(instruction.reached_at)
    if position == len(nodes) - 1:
        raise Rejected('renewal-nothing-remaining', 'the reached point already is the original end')
    walked_segments = tuple(leg['segment'] for leg in chosen['segments'][:position])
    # 已走里程照原单记，只累加原单上的 meters，不重新测量。
    walked_m = sum(leg['meters'] for leg in chosen['segments'][:position])
    parent_remaining_m = chosen['walk_m'] - walked_m
    original_end = nodes[-1]
    return nodes, position, walked_segments, walked_m, parent_remaining_m, original_end


def closure_bypassed(remaining_ids, current_edition):
    # 旧单未走的边若在当前版缺失或不再开放，续签只能绕开。
    open_by_key = {record['id']: record for record in current_edition.access_segment_records}
    return any(edge_id not in open_by_key or open_by_key[edge_id].get('segment_state') != 'open'
               for edge_id in remaining_ids)


def build_bookkeeping(instruction, parent_statement, current_edition):
    nodes, position, walked_segments, walked_m, parent_remaining_m, original_end = locate_parent(instruction, parent_statement)
    chosen = next(item for item in parent_statement['items'] if item.get('accessible_route') == instruction.route_key)
    remaining_ids = tuple(leg['segment'] for leg in chosen['segments'][position:])
    return RenewalBookkeeping(chosen, position, walked_segments, walked_m, parent_remaining_m,
                              original_end, closure_bypassed(remaining_ids, current_edition))
