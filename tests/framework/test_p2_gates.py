from edara.framework.p2.gates import resolve


def test_both_pass_promotes():
    assert resolve("accepted", "aligned").action == "promote"


def test_topic_pass_critic_insufficient_is_repairable():
    assert resolve("insufficient", "aligned").action == "revise_critic"


def test_critic_pass_topic_partial_is_repairable():
    assert resolve("accepted", "partially_aligned").action == "revise_topic"


def test_terminal_misalignment_rejects():
    assert resolve("rejected", "misaligned").action == "reject"
