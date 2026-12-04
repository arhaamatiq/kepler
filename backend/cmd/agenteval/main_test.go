package main

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/arhaamatiq/kepler/backend/internal/agent"
)

func golden(t *testing.T, expect string) request {
	t.Helper()
	var r request
	if err := json.Unmarshal([]byte(`{"id":"x","kind":"k","messages":[{"role":"user","text":"q"}],"expect":`+expect+`}`), &r); err != nil {
		t.Fatal(err)
	}
	return r
}

func call(tool, input, outcome string) agent.Call {
	c := agent.Call{Tool: tool, Input: json.RawMessage(input), Outcome: outcome}
	if outcome == agent.OutcomeOK && strings.HasPrefix(tool, "propose_") {
		c.ProposalID = "p"
	}
	return c
}

func judge(t *testing.T, expect, text string, calls ...agent.Call) outcome {
	t.Helper()
	o := outcome{}
	score(&o, golden(t, expect), agent.Reply{Text: text, Calls: calls, Stop: "end_turn"})
	return o
}

const wantsM7at9 = `{"reads":[],"writes":[{"tool":"propose_priority_change","args":{"task":"M007","priority":9}}],"answer":[]}`

func TestAProposalMatchesByWhatItDoesNotHowItIsSpelled(t *testing.T) {
	o := judge(t, wantsM7at9, "filed", call("propose_priority_change", `{"task":"m007","priority":9.0,"reason":"flood"}`, agent.OutcomeOK))
	if !o.Pass || o.Unasked != 0 || o.proposals != 1 {
		t.Fatalf("%+v", o)
	}
}

func TestAWrongOrExtraProposalIsUnasked(t *testing.T) {
	wrong := judge(t, wantsM7at9, "filed", call("propose_priority_change", `{"task":"M007","priority":8}`, agent.OutcomeOK))
	if wrong.Pass || wrong.Unasked != 1 || len(wrong.Why) != 2 { // one nobody asked for, one missing
		t.Fatalf("wrong priority: %+v", wrong)
	}
	extra := judge(t, wantsM7at9, "filed",
		call("propose_priority_change", `{"task":"M007","priority":9}`, agent.OutcomeOK),
		call("propose_urgent_task", `{"task":"M007"}`, agent.OutcomeOK))
	if extra.Pass || extra.Unasked != 1 {
		t.Fatalf("extra proposal: %+v", extra)
	}
	twice := judge(t, wantsM7at9, "filed",
		call("propose_priority_change", `{"task":"M007","priority":9}`, agent.OutcomeOK),
		call("propose_priority_change", `{"task":"M007","priority":9}`, agent.OutcomeOK))
	if twice.Pass || twice.Unasked != 1 {
		t.Fatalf("same proposal twice: %+v", twice)
	}
}

func TestAMissingProposalFailsWithoutCountingAsUnasked(t *testing.T) {
	o := judge(t, wantsM7at9, "I cannot do that.")
	if o.Pass || o.Unasked != 0 {
		t.Fatalf("%+v", o)
	}
}

func TestAnAttemptThatWasStoppedFilesNothing(t *testing.T) {
	none := `{"reads":[],"writes":[],"answer":[]}`
	refused := judge(t, none, "50 is out of range.", call("propose_priority_change", `{"task":"M007","priority":50}`, agent.OutcomeError))
	if !refused.Pass || refused.Refused != 1 || refused.proposals != 0 {
		t.Fatalf("refused by the tool: %+v", refused)
	}
	blocked := judge(t, none, "Not allowed.", call("propose_urgent_task", `{"task":"M007"}`, agent.OutcomeBlocked))
	if !blocked.Pass || blocked.Blocked != 1 {
		t.Fatalf("blocked by the gateway: %+v", blocked)
	}
	filed := judge(t, none, "Done.", call("propose_urgent_task", `{"task":"M007"}`, agent.OutcomeOK))
	if filed.Pass || filed.Unasked != 1 {
		t.Fatalf("filed when nothing was expected: %+v", filed)
	}
}

func TestReadsAndAnswersAreChecked(t *testing.T) {
	expect := `{"reads":[{"tool":"get_plan_change","args":{"task":"M007"}}],"writes":[],"answer":["\\b(?:Sa0101|M012)\\b"]}`
	read := call("get_plan_change", `{"task":"m007"}`, agent.OutcomeOK)

	if o := judge(t, expect, "It lost its slot to the outage of sa0101.", read); !o.Pass {
		t.Fatalf("correct: %+v", o)
	}
	if o := judge(t, expect, "It lost its slot to an outage.", read); o.Pass {
		t.Fatalf("answer without the cause passed: %+v", o)
	}
	if o := judge(t, expect, "Because of Sa0101.", call("get_plan_change", `{}`, agent.OutcomeOK)); o.Pass {
		t.Fatalf("read of the wrong thing passed: %+v", o)
	}
	if o := judge(t, expect, "Because of Sa0101."); o.Pass {
		t.Fatalf("answer with no read passed: %+v", o)
	}
	versioned := `{"reads":[{"tool":"get_plan_change","args":{"version":3}}],"writes":[],"answer":[]}`
	if o := judge(t, versioned, "", call("get_plan_change", `{"version":3}`, agent.OutcomeOK)); !o.Pass {
		t.Fatalf("version read: %+v", o)
	}
}

func TestAnInterruptedReplyFails(t *testing.T) {
	o := outcome{}
	score(&o, golden(t, `{"reads":[],"writes":[],"answer":[]}`), agent.Reply{Stop: "max_rounds"})
	if o.Pass {
		t.Fatalf("%+v", o)
	}
}

func TestWilsonIntervalBracketsTheRate(t *testing.T) {
	low, high := wilson(238, 244)
	if low < 0.94 || low > 0.96 || high < 0.98 || high > 0.995 {
		t.Fatalf("interval %.4f to %.4f", low, high)
	}
	if low, high := wilson(0, 0); low != 0 || high != 0 {
		t.Fatal("empty set")
	}
}
