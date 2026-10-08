"""One topic-independent observation grid and shared-initial request identity."""
from __future__ import annotations

DIMENSIONS = ('item_id', 'condition_id', 'replicate', 'agent_id', 'round')


def condition_agents(condition, agents):
    """Preserve the declared agent order; v1 uses the complete global roster."""
    by_id = {agent['agent_id']: agent for agent in agents}
    return [by_id[name] for name in condition.get('agent_ids', list(by_id))]


def observation_grid(*, items, conditions, agents, repetitions):
    """Enumerate observation identities; conditions contain effective rounds."""
    if conditions and 'turns' in conditions[0]:
        for item in items:
            for condition in conditions:
                for replicate in range(condition['repetitions']):
                    for turn in condition['turns']:
                        yield (item,condition['condition_id'],replicate,turn['agent_id'],turn['round'])
        return
    for item in items:
        for replicate in range(repetitions):
            for condition in conditions:
                for round_number in range(condition['rounds']):
                    for agent in condition.get('agent_ids', agents):
                        yield (item, condition['condition_id'], replicate, agent, round_number)


def request_identity(observation, *, shared_initial_judgments):
    item, condition, replicate, agent, round_number = observation
    return (item, 'shared-initial' if shared_initial_judgments and round_number == 0 else condition,
            replicate, agent, round_number)
