"""Native extension calls must be observed from the callable's defining module."""
import json
import subprocess
import sys

from edara.agent.resource_usage import wrap,PREFIX


def test_builtin_extension_calls_are_attributed_to_installed_package():
    setup="""import math, importlib.metadata, types
math.__file__='/inputs/environment/math/extension.so'
importlib.metadata.distributions=lambda **kw:[types.SimpleNamespace(
    files=['math/__init__.py'],metadata={'Name':'math-fixture'},version='1.0')]
__file__='/code/prepare.py'
"""
    # sys.audit isolates the exact input-open signal; math.sin emits a real
    # CPython c_call event from the caller frame outside the package directory.
    program="import sys,math\nsys.audit('open','/inputs/data/data.csv','r',0)\nmath.sin(0.5)\n"
    result=subprocess.run([sys.executable,'-I','-c',setup+wrap(program)],capture_output=True,text=True,check=True)
    observation=json.loads(next(line[len(PREFIX):] for line in result.stdout.splitlines() if line.startswith(PREFIX)))
    assert observation['input_paths']==['/inputs/data/data.csv']
    assert observation['packages'][0]['calls_after_input_open']>=1
    assert observation['packages'][0]['modules']==['math']
