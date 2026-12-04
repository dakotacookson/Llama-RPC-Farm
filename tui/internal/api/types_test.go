package api

import (
	"encoding/json"
	"testing"
)

// Regression: the farm returns companion harness liveness as "connected", but
// the TUI used to decode it from "online", so Online was always false and
// connected harnesses showed as offline.
func TestHarnessOnlineDecodesFromConnected(t *testing.T) {
	var h Harness
	payload := []byte(`{"id":"mainrig","name":"mainrig","connected":true,"selected":true}`)
	if err := json.Unmarshal(payload, &h); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if !h.Online {
		t.Fatal("Online should decode from the connected field")
	}
}

func TestHarnessOnlineFalseWhenConnectedFalse(t *testing.T) {
	var h Harness
	payload := []byte(`{"id":"old","name":"old","connected":false}`)
	if err := json.Unmarshal(payload, &h); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if h.Online {
		t.Fatal("Online should be false when connected is false")
	}
}
