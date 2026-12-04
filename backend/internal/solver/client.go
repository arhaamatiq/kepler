// Package solver is the gRPC client for the Python solver service.
package solver

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"

	solverv1 "github.com/arhaamatiq/kepler/backend/gen/solverv1"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

type Client struct {
	conn    *grpc.ClientConn
	rpc     solverv1.SolverClient
	timeout time.Duration

	mu        sync.Mutex
	scenarios map[string]*solverv1.Scenario
}

func Dial(addr string, timeout time.Duration) (*Client, error) {
	conn, err := grpc.NewClient(addr,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithStatsHandler(otelgrpc.NewClientHandler()),
		grpc.WithDefaultCallOptions(grpc.MaxCallRecvMsgSize(64<<20), grpc.MaxCallSendMsgSize(64<<20)),
	)
	if err != nil {
		return nil, err
	}
	return &Client{conn: conn, rpc: solverv1.NewSolverClient(conn), timeout: timeout, scenarios: map[string]*solverv1.Scenario{}}, nil
}

func (c *Client) Close() error { return c.conn.Close() }

// Scenario returns static scenario data, fetched once and cached: it never changes.
func (c *Client) Scenario(ctx context.Context, id string) (*solverv1.Scenario, error) {
	c.mu.Lock()
	sc := c.scenarios[id]
	c.mu.Unlock()
	if sc != nil {
		return sc, nil
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute) // the first load of a scenario plans it
	defer cancel()
	sc, err := c.rpc.Describe(ctx, &solverv1.DescribeRequest{Scenario: id})
	if err != nil {
		return nil, err
	}
	c.mu.Lock()
	c.scenarios[id] = sc
	c.mu.Unlock()
	return sc, nil
}

// Initial asks for the plan an episode starts from.
func (c *Client) Initial(ctx context.Context, id string) (*solverv1.Snapshot, error) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	return c.rpc.Initial(ctx, &solverv1.InitialRequest{Scenario: id})
}

// ErrRejected marks an event the solver refused as invalid for the current
// plan, as opposed to a failure to reach or run the solver.
type ErrRejected struct{ Reason string }

func (e *ErrRejected) Error() string { return "event rejected: " + e.Reason }

// Replan applies an event to the stored plan and returns what to commit.
// A result with violations is turned into a rejection: a plan that breaks a
// constraint is never committed.
func (c *Client) Replan(ctx context.Context, st store.State, id event.Envelope) (store.Result, error) {
	snap := &solverv1.Snapshot{}
	if err := proto.Unmarshal(st.Snapshot, snap); err != nil {
		return store.Result{}, fmt.Errorf("stored snapshot of %s v%d is unreadable: %w", st.Scenario, st.Version, err)
	}
	ctx, cancel := context.WithTimeout(ctx, c.timeout)
	defer cancel()
	reply, err := c.rpc.Replan(ctx, &solverv1.ReplanRequest{Snapshot: snap, Event: id.Event.Proto(id.ID), Validate: true})
	if err != nil {
		if status.Code(err) == codes.InvalidArgument {
			return store.Result{}, &ErrRejected{Reason: status.Convert(err).Message()}
		}
		return store.Result{}, err
	}
	if len(reply.Violations) > 0 {
		return store.Result{}, &ErrRejected{Reason: "solver result violates constraints: " + strings.Join(reply.Violations, "; ")}
	}
	next, err := proto.Marshal(reply.Snapshot)
	if err != nil {
		return store.Result{}, err
	}
	changes, err := json.Marshal(changesJSON(reply.Changes))
	if err != nil {
		return store.Result{}, err
	}
	return store.Result{
		BaseVersion: reply.BaseVersion,
		State: &store.State{
			Scenario: st.Scenario, Version: reply.Snapshot.Version, NowS: reply.Snapshot.NowS,
			Objective: reply.ObjectiveAfter, Snapshot: next,
		},
		Description:     reply.Event,
		ObjectiveBefore: reply.ObjectiveBefore,
		ObjectiveAfter:  reply.ObjectiveAfter,
		SolverMs:        reply.SolverMs,
		Changes:         changes,
	}, nil
}

// FleetState asks the solver for satellite readiness under a stored plan.
func (c *Client) FleetState(ctx context.Context, st store.State) (*solverv1.FleetStateReply, error) {
	snap := &solverv1.Snapshot{}
	if err := proto.Unmarshal(st.Snapshot, snap); err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, c.timeout)
	defer cancel()
	return c.rpc.FleetState(ctx, snap)
}

// Slot and Change are the JSON shape of one plan change, as stored and served.
type Slot struct {
	Satellite string `json:"satellite"`
	StartS    int32  `json:"start_s"`
	EndS      int32  `json:"end_s"`
}

type Change struct {
	Task   string `json:"task"`
	Kind   string `json:"kind"`
	Before *Slot  `json:"before"`
	After  *Slot  `json:"after"`
	Reason string `json:"reason"`
}

func changesJSON(in []*solverv1.Change) []Change {
	out := make([]Change, len(in))
	for i, c := range in {
		out[i] = Change{Task: c.Task, Kind: c.Kind, Before: slot(c.Before), After: slot(c.After), Reason: c.Reason}
	}
	return out
}

func slot(s *solverv1.Slot) *Slot {
	if s == nil {
		return nil
	}
	return &Slot{Satellite: s.Satellite, StartS: s.StartS, EndS: s.EndS}
}
