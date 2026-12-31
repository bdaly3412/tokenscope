"""What a new user meets with an installed TokenScope: answers that must be readable, true and followed by a step that works."""
import json
import sys

import pytest
import synthetic_homes as S

from tokenscope import sources, whatif
from tokenscope.cli import main


@pytest.fixture
def home(tmp_path):
    h = S.Home(tmp_path)
    for i, agent in enumerate(S.AGENTS):
        h.add(agent, S.scenario(11 + i))
    h.ingest()
    return h


def test_whatif_tells_the_profiles_apart(home):
    text = home.cli('whatif', '--home', home.home)
    row = next(x for x in text.splitlines() if x.startswith('compress at 60K'))
    for name in ('claude-code', 'codex', 'opencode', 'default'):
        assert f'{name} ' in row  # they were all cut to "agent:" and "defaul"


def test_whatif_keeps_the_full_name_where_the_short_one_is_taken():
    assert whatif.labels(['agent:codex', 'codex', 'agent:opencode']) == ['agent:codex', 'codex', 'opencode']


def test_waste_says_which_rebuilds_could_not_be_judged(home):
    d = home.json('waste', '--home', home.home, '--source', 'claude-code', '--claude-dir', home.dirs['claude-code'], '--json')
    assert d['idle_gap_rebuilds_unknown'] == 3 and d['idle_gap_rebuilds'] == 0
    text = home.cli('waste', '--home', home.home, '--source', 'claude-code', '--claude-dir', home.dirs['claude-code'])
    assert '3 more calls may be rebuilds after an idle gap' in text  # silence read as: there were none


def test_projects_prints_no_heading_over_nothing(home):
    assert 'delegation trees' not in home.cli('projects', '--home', home.home)
