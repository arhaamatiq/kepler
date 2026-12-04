// Package event defines disruptions as they travel through the backend:
// accepted over HTTP, carried on Kafka, and handed to the solver.
package event

import (
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"

	solverv1 "github.com/arhaamatiq/kepler/backend/gen/solverv1"
)

const (
	Outage      = "outage"
	Urgent      = "urgent"
	Cloud       = "cloud"
	Degradation = "degradation"
)

// Disruption is the JSON body of an event. Which fields apply depends on Type.
type Disruption struct {
	Type       string   `json:"type"`
	TimeS      int32    `json:"time_s"`
	Satellites []string `json:"satellites,omitempty"` // outage
	UntilS     int32    `json:"until_s,omitempty"`    // outage; 0 means the rest of the horizon
	Tasks      []string `json:"tasks,omitempty"`      // urgent
	Windows    []int32  `json:"windows,omitempty"`    // cloud
	Satellite  string   `json:"satellite,omitempty"`  // degradation
	Factor     float64  `json:"factor,omitempty"`     // degradation
}

// Validate checks shape only. Whether the named satellites and tasks exist,
// and whether the time is still ahead of the plan's clock, is for the solver
// to decide, since only it knows the scenario.
func (d Disruption) Validate() error {
	if d.TimeS < 0 {
		return errors.New("time_s must not be negative")
	}
	switch d.Type {
	case Outage:
		if len(d.Satellites) == 0 {
			return errors.New("outage needs at least one satellite")
		}
		if d.UntilS != 0 && d.UntilS <= d.TimeS {
			return errors.New("until_s must be after time_s")
		}
	case Urgent:
		if len(d.Tasks) == 0 {
			return errors.New("urgent request needs at least one task")
		}
	case Cloud:
		if len(d.Windows) == 0 {
			return errors.New("cloud reveal needs at least one window")
		}
	case Degradation:
		if d.Satellite == "" {
			return errors.New("degradation needs a satellite")
		}
		if d.Factor <= 0 || d.Factor >= 1 {
			return errors.New("factor must be between 0 and 1")
		}
	default:
		return fmt.Errorf("unknown event type %q", d.Type)
	}
	return nil
}

// Proto converts to the solver's message.
func (d Disruption) Proto(id uuid.UUID) *solverv1.Event {
	ev := &solverv1.Event{Id: id.String(), TimeS: d.TimeS}
	switch d.Type {
	case Outage:
		ev.Kind = &solverv1.Event_Outage{Outage: &solverv1.Outage{Satellites: d.Satellites, UntilS: d.UntilS}}
	case Urgent:
		ev.Kind = &solverv1.Event_Urgent{Urgent: &solverv1.UrgentRequest{Tasks: d.Tasks}}
	case Cloud:
		ev.Kind = &solverv1.Event_Cloud{Cloud: &solverv1.CloudReveal{Windows: d.Windows}}
	case Degradation:
		ev.Kind = &solverv1.Event_Degradation{Degradation: &solverv1.Degradation{Satellite: d.Satellite, Factor: d.Factor}}
	}
	return ev
}

// Envelope is the Kafka record value: the disruption plus what ingest knows
// about it. ID is the idempotency key that follows the event everywhere.
type Envelope struct {
	ID         uuid.UUID  `json:"id"`
	Scenario   string     `json:"scenario"`
	ReceivedAt time.Time  `json:"received_at"`
	Event      Disruption `json:"event"`
}
