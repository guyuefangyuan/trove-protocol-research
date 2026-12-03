package store

import (
	"errors"
	"testing"
)

func TestEnsurePlayerIsDeterministic(t *testing.T) {
	s := New()
	p := s.EnsurePlayer("acct-1")
	if p.Credits != 1000 {
		t.Fatalf("credits = %d, want 1000", p.Credits)
	}
	if len(p.Items) == 0 {
		t.Fatal("starter inventory is empty")
	}
	// Same account returns the same pointer, not a fresh copy.
	if got := s.EnsurePlayer("acct-1"); got != p {
		t.Fatal("EnsurePlayer returned a different player for the same account")
	}
}

// TestMutationRollback proves the atomic wrapper restores the exact snapshot.
func TestMutationRollback(t *testing.T) {
	s := New()
	if err := s.RunPlayerMutation("acct-1", func(p *Player) error {
		p.Credits = 7
		p.Items = append(p.Items, Item{ID: "temp", Slot: 9})
		return errors.New("boom")
	}); err == nil {
		t.Fatal("expected error")
	}
	p, err := s.Player("acct-1")
	if err != nil {
		t.Fatalf("player: %v", err)
	}
	if p.Credits != 1000 {
		t.Fatalf("credits = %d after rollback, want 1000", p.Credits)
	}
	if itemIndex(p.Items, 0, 9) >= 0 {
		t.Fatal("rolled-back item still present")
	}
}

func TestListingStateMachine(t *testing.T) {
	s := New()
	s.Session("seller")
	s.Session("buyer")

	if _, err := s.CreateListing("acct-seller", 0, 0, 100); err != nil {
		t.Fatalf("create: %v", err)
	}
	// The escrowed stack leaves the inventory.
	p, _ := s.Player("acct-seller")
	if itemIndex(p.Items, 0, 0) >= 0 {
		t.Fatal("escrowed item still in inventory")
	}

	// Self-purchase is forbidden.
	if _, err := s.PurchaseListing("acct-seller", 1); !errors.Is(err, ErrForbidden) {
		t.Fatalf("self purchase error = %v, want forbidden", err)
	}

	o, err := s.PurchaseListing("acct-buyer", 1)
	if err != nil {
		t.Fatalf("purchase: %v", err)
	}
	if o.Price != 100 {
		t.Fatalf("order price = %d", o.Price)
	}
	bp, _ := s.Player("acct-buyer")
	if bp.Credits != 900 {
		t.Fatalf("buyer credits = %d, want 900", bp.Credits)
	}
	found := false
	for _, it := range bp.Items {
		if it.ID == "starter-sword" {
			found = true
		}
	}
	if !found {
		t.Fatal("buyer did not receive the escrowed item")
	}

	// A sold row cannot be cancelled.
	if err := s.CancelListing("acct-seller", 1); !errors.Is(err, ErrInvalidState) {
		t.Fatalf("cancel sold = %v, want invalid state", err)
	}

	if err := s.ClaimListing("acct-seller", 1); err != nil {
		t.Fatalf("claim: %v", err)
	}
	// Claiming twice fails.
	if err := s.ClaimListing("acct-seller", 1); !errors.Is(err, ErrInvalidState) {
		t.Fatalf("double claim = %v, want invalid state", err)
	}
}

func TestCancelRestoresItem(t *testing.T) {
	s := New()
	s.Session("seller")
	id, err := s.CreateListing("acct-seller", 0, 1, 50)
	if err != nil {
		t.Fatalf("create: %v", err)
	}
	if err := s.CancelListing("acct-seller", id); err != nil {
		t.Fatalf("cancel: %v", err)
	}
	p, _ := s.Player("acct-seller")
	if itemIndex(p.Items, 0, 1) < 0 {
		t.Fatal("cancelled item was not restored to its slot")
	}
	l, _ := s.Listing(id)
	if l.Status != ListingCancelled {
		t.Fatalf("status = %s, want cancelled", l.Status)
	}
}

func TestBoundItemsCannotBeListed(t *testing.T) {
	s := New()
	s.Session("seller")
	if err := s.RunPlayerMutation("acct-seller", func(p *Player) error {
		p.Items[0].Bound = true
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := s.CreateListing("acct-seller", 0, 0, 10); !errors.Is(err, ErrItemBound) {
		t.Fatalf("bound listing error = %v, want item bound", err)
	}
}

// TestLocalIndexMappingIsExplicit is the core of
// MARKETPLACE_CORRELATION_LOCAL_INDEX_FIX_20260916.md: no mapping, no cancel.
func TestLocalIndexMappingIsExplicit(t *testing.T) {
	s := New()
	s.Session("seller")
	id, err := s.CreateListing("acct-seller", 0, 0, 10)
	if err != nil {
		t.Fatalf("create: %v", err)
	}
	if _, err := s.ResolveLocalListing("seller", 4); !errors.Is(err, ErrNoMapping) {
		t.Fatalf("resolve without mapping = %v, want ErrNoMapping", err)
	}
	if err := s.BindLocalListing("seller", 4, id); err != nil {
		t.Fatalf("bind: %v", err)
	}
	got, err := s.ResolveLocalListing("seller", 4)
	if err != nil || got != id {
		t.Fatalf("resolve = %d, %v; want %d", got, err, id)
	}
	s.ConsumeLocalListing("seller", 4)
	if _, err := s.ResolveLocalListing("seller", 4); !errors.Is(err, ErrNoMapping) {
		t.Fatal("mapping should be consumed")
	}
}

func TestTransferMergesAndSplitsStacks(t *testing.T) {
	s := New()
	s.Session("p")
	// Give the starter stack two units so a split leaves the source populated.
	if err := s.RunPlayerMutation("acct-p", func(p *Player) error {
		p.Items[0].Quantity = 2
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	// Split one unit off slot 0 into an empty container.
	if err := s.TransferItem("acct-p", 0, 0, 2, 0, 1); err != nil {
		t.Fatalf("split: %v", err)
	}
	p, _ := s.Player("acct-p")
	src := itemIndex(p.Items, 0, 0)
	dst := itemIndex(p.Items, 2, 0)
	if src < 0 || dst < 0 {
		t.Fatalf("split produced wrong slots: %+v", p.Items)
	}

	// Merge back.
	if err := s.TransferItem("acct-p", 2, 0, 0, 0, 1); err != nil {
		t.Fatalf("merge: %v", err)
	}
	p, _ = s.Player("acct-p")
	if itemIndex(p.Items, 2, 0) >= 0 {
		t.Fatal("source stack was not removed after merging")
	}
}

func TestTransferRejectsDifferentStacksInSameSlot(t *testing.T) {
	s := New()
	s.Session("p")
	if err := s.RunPlayerMutation("acct-p", func(p *Player) error {
		p.Items = append(p.Items, Item{ID: "other", Quantity: 1, Slot: 3, Container: 0})
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err := s.TransferItem("acct-p", 0, 0, 0, 3, 1); !errors.Is(err, ErrSlotOccupied) {
		t.Fatalf("merge into different stack = %v, want ErrSlotOccupied", err)
	}
}

func TestResetSessionStateClearsMappings(t *testing.T) {
	s := New()
	s.Session("seller")
	id, _ := s.CreateListing("acct-seller", 0, 0, 10)
	if err := s.BindLocalListing("seller", 1, id); err != nil {
		t.Fatal(err)
	}
	s.ResetSessionState("seller")
	if _, err := s.ResolveLocalListing("seller", 1); !errors.Is(err, ErrNoMapping) {
		t.Fatal("reset did not clear the session mapping")
	}
}
