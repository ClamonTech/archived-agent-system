from __future__ import annotations

from src.planner import _detect_current_phase


def test_detect_in_progress_phase():
    md = """## Milestones

### Phase 1: Scaffold
- Project setup, basic structure, CI
- Status: complete

### Phase 2: Core Features
- User auth, main game loop, database
- Status: in-progress

### Phase 3: Polish
- UI improvements
- Status: planned
"""
    name, desc = _detect_current_phase(md)
    assert name == "Phase 2: Core Features"
    assert "User auth" in desc
    assert "in-progress" in desc


def test_detect_first_non_complete_when_no_in_progress():
    md = """## Milestones

### Phase 1: Scaffold
- Setup
- Status: complete

### Phase 2: Core Features
- Auth, game loop
- Status: planned

### Phase 3: Polish
- UI stuff
- Status: planned
"""
    name, desc = _detect_current_phase(md)
    assert name == "Phase 2: Core Features"


def test_no_milestones_returns_none():
    md = """## Project Goal
Build a web app.
"""
    name, desc = _detect_current_phase(md)
    assert name is None
    assert desc is None


def test_all_complete_returns_none():
    md = """## Milestones

### Phase 1: Scaffold
- Setup
- Status: complete

### Phase 2: Core
- Auth
- Status: complete
"""
    name, desc = _detect_current_phase(md)
    assert name is None
    assert desc is None


def test_case_insensitive_status():
    md = """## Milestones

### Phase 1: Scaffold
- Setup
- Status: Complete

### Phase 2: Core
- Auth
- Status: In-Progress
"""
    name, desc = _detect_current_phase(md)
    assert name == "Phase 2: Core"
