import json
import re

from typer.testing import CliRunner

from cartograph.cli import app


def test_broader_cli_reports_repeated_cases():
    result = CliRunner().invoke(app, ['agent-eval', '--suite', 'broader', '--repeats', '2'])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report['state'] == 'passed'
    assert report['summary']['total_cases'] == 16
    assert report['llm_behavior_verified'] is False


def test_core_repeat_argument_is_not_silently_ignored():
    result = CliRunner().invoke(app, ['agent-eval', '--suite', 'core', '--repeats', '2'])
    assert result.exit_code == 2
    plain = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', result.output)
    assert '--repeats applies' in plain


def test_failed_scenario_exits_nonzero(monkeypatch):
    import cartograph.workflow_scenarios as scenarios
    monkeypatch.setattr(scenarios, 'run_scenarios', lambda **kw: {'state': 'failed', 'failures': ['scope']})
    result = CliRunner().invoke(app, ['agent-eval', '--suite', 'broader'])
    assert result.exit_code == 2
    assert json.loads(result.stdout)['state'] == 'failed'
