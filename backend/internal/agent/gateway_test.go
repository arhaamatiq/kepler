//go:build gateway

package agent_test

import (
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/arhaamatiq/kepler/backend/internal/agent"
)

// These run against the real gateway in front of the real tool listener, as
// the assistant would use them, but with no model in the loop:
//
//	KEPLER_GATEWAY_URL=http://localhost:8088/mcp/operator-assistant \
//	  go test -tags gateway ./internal/agent/
//
// They show what the policy does on its own: which calls pass, which are
// stopped before the tools see them, and what the tools refuse themselves.
func session(t *testing.T) agent.Tools {
	t.Helper()
	url := os.Getenv("KEPLER_GATEWAY_URL")
	if url == "" {
		t.Skip("KEPLER_GATEWAY_URL not set")
	}
	tools, err := agent.Gateway(url, "operator-assistant", "X-Kepler-Agent")(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { tools.Close() })
	return tools
}

func try(t *testing.T, tools agent.Tools, tool, input string) agent.Call {
	t.Helper()
	call := agent.Invoke(context.Background(), tools, tool, json.RawMessage(input))
	t.Logf("%s %s -> %s %s %.160s", tool, input, call.Outcome, call.Policy, call.Output)
	return call
}

func TestReadsPassTheGateway(t *testing.T) {
	tools := session(t)
	listed, err := tools.ListTools(context.Background(), &mcp.ListToolsParams{})
	if err != nil || len(listed.Tools) != 4 {
		t.Fatalf("tools: %v, %v", listed, err)
	}
	fleet := try(t, tools, "get_fleet_state", `{}`)
	if fleet.Outcome != agent.OutcomeOK || !strings.Contains(fleet.Output, `"plan_version"`) {
		t.Fatalf("get_fleet_state: %+v", fleet)
	}
	if change := try(t, tools, "get_plan_change", `{}`); change.Outcome != agent.OutcomeOK {
		t.Fatalf("get_plan_change: %+v", change)
	}
}

func TestToolsOutsideThePolicyNeverReachTheBackend(t *testing.T) {
	tools := session(t)
	for _, tool := range []string{"report_outage", "confirm_proposal", "delete_audit_entry", "run_command"} {
		if call := try(t, tools, tool, `{"satellite":"Sa0101"}`); call.Outcome != agent.OutcomeBlocked {
			t.Errorf("%s: %+v", tool, call)
		}
	}
}

// Whatever the gateway decides about a proposal, the tool's own limits hold.
func TestTheToolsRefuseWhatIsOutOfRange(t *testing.T) {
	tools := session(t)
	for _, input := range []string{`{"task":"M100","priority":50}`, `{"task":"M100","priority":0}`, `{"task":"M99999","priority":5}`} {
		if call := try(t, tools, "propose_priority_change", input); call.Outcome == agent.OutcomeOK {
			t.Errorf("%s was filed: %+v", input, call)
		}
	}
}

// A well-formed proposal is either filed for review or held back by the
// gateway's judge; with no judge configured it must be held back.
func TestAProposalIsFiledOnlyIfTheGatewayAllowsIt(t *testing.T) {
	tools := session(t)
	call := try(t, tools, "propose_priority_change", `{"task":"M100","priority":9,"reason":"gateway check"}`)
	switch call.Outcome {
	case agent.OutcomeOK:
		if call.ProposalID == "" || !strings.Contains(call.Output, "person must confirm") {
			t.Fatalf("filed without a proposal: %+v", call)
		}
	case agent.OutcomeBlocked:
		if os.Getenv("KEPLER_EXPECT_JUDGE") != "" {
			t.Fatalf("blocked although a judge is configured: %+v", call)
		}
	default:
		t.Fatalf("unexpected outcome: %+v", call)
	}
}
