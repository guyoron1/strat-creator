"""AISDLC-944: the consistency reviewer reports contradictions and never moves the approval gate.

Builds on #118's informational-reviewer boundary (review_composition.INFORMATIONAL).
"""
import re
import sys

import pytest
from review_composition_support import ROOT, composition, prepare

sys.path.insert(0, str(ROOT / "scripts"))
from publish_review import review_comment  # noqa: E402

SKILL = (ROOT / ".claude/skills/strategy-consistency-review/SKILL.md").read_text()

# Reports shaped exactly as the skill's Output section asks; the finding quotes the ticket's Example A.
FOUND = """### {key}: Data registry backend

```yaml
consistency_result:
  status: contradictions-found
  finding_severities: [high]
```

**Consistency**: contradictions-found
**Findings**:
- **[within-strategy]** Provisioning mechanism — high
  - Statement A: "Registry creation is also possible via GitOps (DataRegistry CR manifest)" — `High Level Requirements`
  - Statement B: "No new CRD is introduced" — `Technical Approach`
  - Why both cannot hold: the requirement names a new resource kind the approach rules out.
  - Question for sign-off: Is DataRegistry a business name for the FeatureStore CR, or a new CR?

**Recommendation**: revise"""
CLEAR = """### {key}: Data registry backend

```yaml
consistency_result:
  status: clear
  finding_severities: []
```

**Consistency**: clear
**Findings**: none identified

**Recommendation**: approve"""


@pytest.fixture
def target(tmp_path):
    key, rfe = "STRAT-9601", "RHAIRFE-9601"
    path = tmp_path / "artifacts/strat-tasks" / f"{key}.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nstrat_id: {key}\nsource_rfe: {rfe}\njira_key: null\ntitle: Data registry backend\n"
                    "priority: Major\nstatus: Refined\n---\n## Strategy\nAuthored strategy.\n")
    return tmp_path, key, rfe


def run(root, key, rfe, scores, consistency, late):
    """Compose a review from the four scored reports plus one consistency report."""
    _, reports = prepare(root, key, rfe, scores, finish=False, informational={"consistency": consistency})
    report = (FOUND if consistency == "revise" else CLEAR).format(key=key)
    reports["consistency"]["tool_response"]["result"] = report
    for role, event in reports.items():
        if late and role == "consistency":
            # Interactive mode: the Skill call returns a launch receipt; the fork delivers at SubagentStop.
            launch = {**event, "tool_response": {**event["tool_response"], "result": "Skill launched."}}
            assert "pending" in composition.capture(launch)
            composition.capture({"cwd": event["cwd"], "session_id": event["session_id"],
                                 "hook_event_name": "SubagentStop", "agent_type": "strat-reviewer",
                                 "agent_id": event["tool_response"]["agentId"], "stop_hook_active": False,
                                 "last_assistant_message": report})
        else:
            composition.capture(event)
    composition.compose(root, key)
    return composition.verify_review(root, key), report


@pytest.mark.parametrize("late", [False, True], ids=["direct", "late-delivery"])
@pytest.mark.parametrize("scores,consistency", [((2, 2, 2, 2), "revise"), ((1, 1, 1, 1), "approve")],
                         ids=["gate-passes-with-contradictions", "gate-fails-without-contradictions"])
def test_contradictions_are_reported_but_never_move_the_gate(target, scores, consistency, late):
    root, key, rfe = target
    manifest, report = run(root, key, rfe, scores, consistency, late)
    values = dict(zip(composition.ROLES, scores), total=sum(scores))
    assert manifest["decision"] == composition.numeric_decision(values), "numeric scores alone decide"
    assert manifest["reports"]["consistency"]["recommendation"] == consistency
    assert "consistency" not in manifest["scores"]
    review = (root / manifest["review"]["path"]).read_text()
    front, body = review.split("---", 2)[1:]
    assert f"consistency: {consistency}" in front
    # The findings reach the human reader verbatim, under the heading refine reads.
    assert f"## Consistency Review: {key}\n\n{report}" in body
    assert "| consistency (informational) |" in body
    assert "consistency" not in body.split("## Disagreements")[1].split("## Scorer assessment")[0]
    comment = review_comment(root / manifest["review"]["path"], {"key": key, **manifest["decision"]})
    assert "consistency" not in comment.split("**Specialist dissent or skip:**")[1].splitlines()[0]


def test_missing_consistency_report_does_not_block_composition(target):
    root, key, rfe = target
    prepare(root, key, rfe, (2, 2, 2, 2))
    manifest = composition.verify_review(root, key)
    assert "consistency" not in manifest["reports"]
    assert manifest["decision"]["recommendation"] == "approve"


def test_reviewer_is_read_only_and_scope_enforced():
    front = SKILL.split("---", 2)[1]
    assert re.search(r"^allowed-tools: Read, Grep, Glob$", front, re.M), "it reports, never edits"
    assert re.search(r"^agent: strat-reviewer$", front, re.M), "the reviewer scope hooks apply"
    assert re.search(r"^context: fork$", front, re.M)
    assert "REVIEW_SCOPE_TARGET: $ARGUMENTS\nREVIEW_SCOPE_ROLE: consistency\n" in SKILL


def test_reviewer_verdict_is_derived_from_its_structured_result():
    assert "status: clear            # or: contradictions-found" in SKILL
    assert "`revise` when `status` is `contradictions-found`, otherwise `approve`" in SKILL
    assert "never changes the approval gate" in SKILL
    # Exact quotes, never paraphrase: the failure mode the 2026-12 audit found in single-model review.
    assert "Quote each statement exactly" in SKILL and "is not a finding" in SKILL


def test_reviewer_checks_every_source_the_ticket_names():
    for source in ("carried over from the RFE", "Business Need", "Staff Engineer / SME Input",
                   "architecture context", ".context/architecture-context/overlays/"):
        assert source in SKILL, source


def test_refine_treats_consistency_findings_as_contradictions_to_reconcile():
    refine = (ROOT / ".claude/skills/strategy-refine/SKILL.md").read_text()
    line = next(line for line in refine.splitlines() if "Address each reviewer's concerns" in line)
    assert "Consistency Review" in line and "Reconcile Contradictions" in line
