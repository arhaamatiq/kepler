package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"time"

	"github.com/google/uuid"

	"github.com/arhaamatiq/kepler/backend/internal/agent"
	"github.com/arhaamatiq/kepler/backend/internal/bus"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/proposal"
)

// Proposals builds the service that holds agent proposals for review. A
// confirmed proposal is produced to the disruptions topic like any event.
func (s *Server) Proposals(planner proposal.Planner) *proposal.Service {
	return &proposal.Service{
		Store: s.Store, Planner: planner,
		Submit: func(ctx context.Context, env event.Envelope) error {
			if code := s.produce(ctx, bus.TopicDisruptions, env.Scenario, env); code != http.StatusAccepted {
				return fmt.Errorf("ingest is saturated or the broker is unavailable (%d)", code)
			}
			return nil
		},
	}
}

func (s *Server) listProposals(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	out, err := s.Store.Proposals(r.Context(), id, r.URL.Query().Get("status"), int(min(queryInt(r, "limit", 50), 500)))
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	writeJSON(w, http.StatusOK, out)
}

// decideProposal is the only way a proposal takes effect, and it is not one
// of the agent's tools: a person presses the button.
func (s *Server) decideProposal(confirm bool) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if s.Review == nil {
			fail(w, http.StatusNotFound, "proposals are not enabled")
			return
		}
		id, err := uuid.Parse(r.PathValue("proposal"))
		if err != nil {
			fail(w, http.StatusBadRequest, "proposal id must be a UUID")
			return
		}
		var body struct {
			By string `json:"by"`
		}
		if r.ContentLength != 0 {
			if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16)).Decode(&body); err != nil {
				fail(w, http.StatusBadRequest, "body is not valid JSON: "+err.Error())
				return
			}
		}
		if body.By == "" {
			body.By = "operator"
		}
		decide := s.Review.Reject
		if confirm {
			decide = s.Review.Confirm
		}
		p, err := decide(r.Context(), id, body.By)
		var moved *proposal.ErrMoved
		switch {
		case errors.As(err, &moved):
			// Still pending, with a preview against the plan as it is now.
			writeJSON(w, http.StatusConflict, map[string]any{"error": err.Error(), "proposal": moved.Proposal})
		case errors.Is(err, proposal.ErrNotFound):
			fail(w, http.StatusNotFound, err.Error())
		case errors.Is(err, proposal.ErrDecided):
			fail(w, http.StatusGone, err.Error())
		case err != nil:
			fail(w, http.StatusServiceUnavailable, err.Error())
		default:
			writeJSON(w, http.StatusOK, p)
		}
	}
}

func (s *Server) agentStatus(w http.ResponseWriter, _ *http.Request) {
	out := map[string]any{"enabled": s.Agent != nil}
	if s.Agent != nil {
		out["model"] = s.Agent.ModelID
	}
	writeJSON(w, http.StatusOK, out)
}

// askAgent runs the assistant on a conversation and returns its answer with
// every tool call it made. The conversation is held by the caller: nothing
// about it is kept here between requests.
func (s *Server) askAgent(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	if s.Agent == nil {
		fail(w, http.StatusServiceUnavailable, "the operator assistant is not configured")
		return
	}
	var body struct {
		Messages []agent.Turn `json:"messages"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 256<<10)).Decode(&body); err != nil {
		fail(w, http.StatusBadRequest, "body is not valid JSON: "+err.Error())
		return
	}
	select {
	case s.asking <- struct{}{}:
		defer func() { <-s.asking }()
	default:
		w.Header().Set("Retry-After", "5")
		fail(w, http.StatusServiceUnavailable, "the assistant is busy; try again shortly")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Minute)
	defer cancel()
	reply, err := s.Agent.Respond(ctx, id, body.Messages)
	switch {
	case errors.Is(err, agent.ErrBusy):
		s.Metrics.AgentRequests.WithLabelValues("busy").Inc()
		w.Header().Set("Retry-After", "5")
		fail(w, http.StatusServiceUnavailable, err.Error())
	case errors.Is(err, agent.ErrUnavailable):
		s.Metrics.AgentRequests.WithLabelValues("unavailable").Inc()
		fail(w, http.StatusServiceUnavailable, err.Error())
	case errors.Is(err, agent.ErrConversation):
		fail(w, http.StatusBadRequest, err.Error())
	case err != nil:
		s.Metrics.AgentRequests.WithLabelValues("failed").Inc()
		fail(w, http.StatusBadGateway, err.Error())
	default:
		s.Metrics.AgentRequests.WithLabelValues(reply.Stop).Inc()
		for _, call := range reply.Calls {
			s.Metrics.AgentCalls.WithLabelValues(call.Tool, call.Outcome).Inc()
		}
		writeJSON(w, http.StatusOK, reply)
	}
}
