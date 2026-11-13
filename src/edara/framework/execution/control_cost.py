"""An optional cost ceiling over original attempt liabilities, not another ledger."""
from .store import has_table, row
from .service import RuntimeControlError

PROTOCOL = 'control-cost/v1'
CONTROL_KINDS = ('policy_selection', 'policy_audit', 'startup_audit', 'topic_plan', 'topic_plan_v2', 'output_correction')


def validate(config):
    policy = config.get('control_cost_policy')
    if policy is None:
        return
    if (not isinstance(policy, dict) or set(policy) != {'protocol', 'limit_microusd'}
            or policy['protocol'] != PROTOCOL or type(policy['limit_microusd']) is not int
            or policy['limit_microusd'] <= 0):
        raise RuntimeControlError('execution_config_invalid', 'Invalid frozen control-cost policy')


def usage(conn):
    """Topic cumulative: successor roots cannot reset the same topic's overhead."""
    kinds = ','.join('?' for _ in CONTROL_KINDS)
    result = {'settled': 0, 'held': 0, 'unknown': 0}
    if has_table(conn, 'execution_attempts'):
        result = row(conn, f"SELECT COALESCE(SUM(a.cost_microusd),0) settled, "
        "COALESCE(SUM(a.held_microusd),0) held, "
        "COALESCE(SUM(CASE WHEN a.transport_status='outcome_unknown' OR a.billing_status='billing_unknown' "
        "THEN a.held_microusd ELSE 0 END),0) unknown "
        "FROM execution_attempts a JOIN execution_operations o ON o.operation_id=a.operation_id "
        "JOIN calls c ON c.call_id=a.operation_id "
        f"WHERE c.kind IN ({kinds}) OR a.number>1 "
            "OR json_type(o.request_json,'$.capacity_recovery') IS NOT NULL", CONTROL_KINDS)
    if has_table(conn, 'calls'):
        exclude = (' AND NOT EXISTS (SELECT 1 FROM execution_operations o WHERE o.operation_id=c.call_id)'
                   if has_table(conn, 'execution_operations') else '')
        legacy = row(conn, "SELECT COALESCE(SUM(c.cost_microusd),0) settled, "
            "COALESCE(SUM(c.held_microusd),0) held, "
            "COALESCE(SUM(CASE WHEN c.phase IN ('unknown','dispatching','received_raw') "
            "THEN c.held_microusd ELSE 0 END),0) unknown FROM calls c "
            f"WHERE c.kind IN ({kinds})" + exclude, CONTROL_KINDS)
        result = {key: result[key] + legacy[key] for key in result}
    return result


def check(conn, config, operation_id, number, quote):
    validate(config)
    policy = config.get('control_cost_policy')
    if not policy:
        return
    operation = row(conn, 'SELECT c.kind,o.request_json FROM calls c JOIN execution_operations o '
                    'ON c.call_id=o.operation_id WHERE c.call_id=?', (operation_id,))
    import json
    controlled = (operation['kind'] in CONTROL_KINDS or number > 1
                  or 'capacity_recovery' in json.loads(operation['request_json']))
    if not controlled:
        return
    spent = usage(conn)
    if spent['settled'] + spent['held'] + quote > policy['limit_microusd']:
        raise RuntimeControlError('budget_exceeded', 'Control-cost reservation exceeds its frozen ceiling',
            diagnostics={'boundary': PROTOCOL, 'usage': spent, 'quote_microusd': quote,
                         'limit_microusd': policy['limit_microusd']})
