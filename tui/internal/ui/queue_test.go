package ui

import "testing"

func TestRemoveLastQueuedPopsNewest(t *testing.T) {
	m := New(Options{})
	m.queue = []string{"first", "second", "third"}

	m.removeLastQueued()

	if len(m.queue) != 2 || m.queue[0] != "first" || m.queue[1] != "second" {
		t.Fatalf("queue after removeLastQueued = %+v, want [first second]", m.queue)
	}
	if m.notice == "" {
		t.Fatal("expected a removal notice")
	}
}

func TestRemoveLastQueuedNoopWhenEmpty(t *testing.T) {
	m := New(Options{})
	m.removeLastQueued()
	if len(m.queue) != 0 {
		t.Fatalf("queue = %+v, want empty", m.queue)
	}
}

func TestQueuePickerRemovesSelectedItem(t *testing.T) {
	m := New(Options{})
	m.queue = []string{"a", "b", "c"}
	lp := &listPicker{
		Kind: "queue",
		Items: []pickerItem{
			{ID: "0", Label: "1. a"},
			{ID: "1", Label: "2. b", Selected: true},
			{ID: "2", Label: "3. c"},
		},
	}

	_ = m.applyListPicker(lp)

	if len(m.queue) != 2 || m.queue[0] != "a" || m.queue[1] != "c" {
		t.Fatalf("queue after picker removal = %+v, want [a c]", m.queue)
	}
}
