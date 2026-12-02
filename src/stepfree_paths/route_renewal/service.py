from dataclasses import replace
from hashlib import sha256

from ..contracts import encode
from ..corridor_revisions.index_storage import load_leg_release
from ..waypoint_intake.service import parse_leg_query
from ..walkway_graph.service import retrieve_access_segments
from ..ramp_constraints.service import screen_access_segments, visible_access_segments
from ..gate_windows.service import context_for_access_segments
from ..safe_detours.service import order_leg_matches
from ..route_sheet.service import write_route_sheet
from .contracts import (ORIGINAL_END_HANDOFF, REBOOK_HANDOFF, RENEWAL_MARKER, RENEWAL_OPTION,
                        NO_ROUTE_REASON, build_bookkeeping)


def withdrawal_operation(token):
    return 'renew-' + sha256(token.encode()).hexdigest()[:16]


def renewal_block(bookkeeping, withdrawal, reached, response):
    reached_original_end = bool(response['items'])
    block = {
        'renewed_from': response.get('renewed_from'),
        'selected_route': bookkeeping.parent_item['accessible_route'],
        'reached_at': reached,
        'original_end': bookkeeping.original_end,
        'walked_m': bookkeeping.walked_m,
        'parent_remaining_m': bookkeeping.parent_remaining_m,
        'withdrawn_segments': sorted(bookkeeping.walked_segment_ids),
        'withdrawal_revision': withdrawal['revision'],
        'closure_detour': bookkeeping.closure_detour,
        ORIGINAL_END_HANDOFF: reached_original_end,
        REBOOK_HANDOFF: not reached_original_end,
    }
    if reached_original_end:
        block['renewed_remaining_m'] = response['items'][0]['walk_m']
        block['shorter_than_parent_remaining'] = block['renewed_remaining_m'] < bookkeeping.parent_remaining_m
    return block


def reseal_receipt(response):
    body = {field: value for field, value in response.items() if field != 'request_id'}
    response['receipt'] = sha256(encode(body).encode()).hexdigest()[:24]


def perform_renewal(store, leg_head, parent, need, instruction, registry):
    pre_edition = load_leg_release(store, leg_head, leg_head)
    bookkeeping = build_bookkeeping(instruction, parent, pre_edition)
    operation_id = withdrawal_operation(need.leg_token)
    withdrawal = registry.commit_renewal_withdrawals(store, leg_head, operation_id, bookkeeping.walked_segment_ids)
    new_head = withdrawal['revision']
    edition = load_leg_release(store, new_head, new_head)

    renewed_options = {key: value for key, value in need.options.items() if key != RENEWAL_OPTION}
    synthetic = replace(need, text=f'{instruction.reached_at} > {bookkeeping.original_end}',
                        options=renewed_options, previous=None, leg_edition_id=None)
    leg_query = parse_leg_query(synthetic, edition.leg_rules)
    visible, exclusions = visible_access_segments(edition, leg_query)
    pool = retrieve_access_segments(leg_query, edition, visible)
    screened = screen_access_segments(pool.leg_matches, leg_query, edition.leg_rules)
    if exclusions:
        screened = replace(screened, leg_rejections=screened.leg_rejections | exclusions)
    contextual = context_for_access_segments(screened.leg_eligible, leg_query, edition, None)
    selected = order_leg_matches(contextual, leg_query, edition.leg_rules)
    response = write_route_sheet(edition, leg_query, pool, screened, contextual, selected)

    if not response['items']:
        # 余程无法接回原终点：保留人工接应指引，并标记需要另约接应点。
        response['reasons'][NO_ROUTE_REASON] = 1
    response['renewed_from'] = need.previous
    response[RENEWAL_MARKER] = renewal_block(bookkeeping, withdrawal, instruction.reached_at, response)
    reseal_receipt(response)
    return response, new_head
