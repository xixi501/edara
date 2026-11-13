"""Optional frozen wall-clock boundary for new attempts; saved raw stays consumable."""
import math
from .service import RuntimeControlError


def validate(config):
    value = config.get('dispatch_deadline_epoch')
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value <= 0):
        raise RuntimeControlError('execution_config_invalid', 'Dispatch deadline must be a positive finite UTC epoch')


def check(config, clock):
    validate(config)
    deadline = config.get('dispatch_deadline_epoch')
    if deadline is not None and clock >= deadline:
        raise RuntimeControlError('runtime_paused', 'Frozen dispatch deadline reached',
            diagnostics={'boundary': 'dispatch-deadline/v1', 'deadline_epoch': deadline})
