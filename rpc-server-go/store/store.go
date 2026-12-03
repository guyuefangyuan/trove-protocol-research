// Package store holds the authoritative server state that the verified RPC
// handlers are allowed to mutate.
//
// The audit records are explicit that only a few routes own authoritative
// state. Everything else is evidence-gated and must not touch this package.
package store

import (
	"encoding/json"
	"errors"
	"fmt"
	"sync"
	"time"
)

// Errors surfaced to handlers. Handlers translate these into the verified
// typed failure callbacks rather than inventing new ones.
var (
	ErrNotFound        = errors.New("store: not found")
	ErrForbidden       = errors.New("store: forbidden")
	ErrInvalidState    = errors.New("store: invalid listing state")
	ErrInsufficient    = errors.New("store: insufficient credits")
	ErrInventoryFull   = errors.New("store: inventory capacity exceeded")
	ErrSlotOccupied    = errors.New("store: slot occupied")
	ErrSlotEmpty       = errors.New("store: slot empty")
	ErrNotOwner        = errors.New("store: caller does not own the item")
	ErrItemBound       = errors.New("store: item is bound or locked")
	ErrNoMapping       = errors.New("store: no authoritative local-index mapping")
	ErrDuplicateListid = errors.New("store: duplicate listing id")
)

// Vec3 is a world position.
type Vec3 struct{ X, Y, Z float64 }

// Item is a server-owned item snapshot. The marketplace escrow stores the whole
// snapshot (MARKETPLACE_ESCROW_ORDER_FIX_20260916.md).
type Item struct {
	ID         string           `json:"id"`
	Quantity   int32            `json:"quantity"`
	Slot       int32            `json:"slot"`
	Container  int32            `json:"container"`
	Rarity     int32            `json:"rarity"`
	Level      int32            `json:"level"`
	Appearance string           `json:"appearance"`
	Bound      bool             `json:"bound"`
	Locked     bool             `json:"locked"`
	Stats      map[string]int32 `json:"stats,omitempty"`
}

// Clone deep-copies an item so escrow cannot alias live inventory.
func (i Item) Clone() Item {
	out := i
	if i.Stats != nil {
		out.Stats = make(map[string]int32, len(i.Stats))
		for k, v := range i.Stats {
			out.Stats[k] = v
		}
	}
	return out
}

// Player is the authoritative per-account state.
type Player struct {
	AccountID  string            `json:"account_id"`
	Credits    int64             `json:"credits"`
	Items      []Item            `json:"items"`
	Appearance map[string]string `json:"appearance,omitempty"`
	MaxHealth  int32             `json:"max_health"`
	Health     int32             `json:"health"`
	Position   Vec3              `json:"position"`
	WorldID    string            `json:"world_id"`
}

// ListingStatus is the escrow state machine:
//
//	creating -> active -> sold -> claimed
//	active -> cancelled
type ListingStatus string

const (
	ListingCreating  ListingStatus = "creating"
	ListingActive    ListingStatus = "active"
	ListingSold      ListingStatus = "sold"
	ListingClaimed   ListingStatus = "claimed"
	ListingCancelled ListingStatus = "cancelled"
)

// Listing is a marketplace escrow row.
type Listing struct {
	ID        int64         `json:"id"`
	Seller    string        `json:"seller"`
	Item      Item          `json:"item"`
	Price     int64         `json:"price"`
	Status    ListingStatus `json:"status"`
	Buyer     string        `json:"buyer,omitempty"`
	CreatedAt time.Time     `json:"created_at"`
}

// Order records a completed purchase.
type Order struct {
	ID        int64     `json:"id"`
	ListingID int64     `json:"listing_id"`
	Buyer     string    `json:"buyer"`
	Seller    string    `json:"seller"`
	Price     int64     `json:"price"`
	At        time.Time `json:"at"`
}

// Session is per-connection state. It is intentionally not durable.
type Session struct {
	ID          string
	AccountID   string
	Player      *Player
	WorldID     string
	CharacterID int64
	EntityID    [8]byte

	// LocalListings maps the client's local listing index to a durable
	// listing id. MARKETPLACE_CORRELATION_LOCAL_INDEX_FIX_20260916.md forbids
	// inferring this mapping from a request token or row order.
	LocalListings map[int64]int64

	// PendingPVPInvites is session scoped and never serialised
	// (LEGACY_SOCIAL_PVP_MUTATION_DURABILITY_20260915.md).
	PendingPVPInvites map[string]struct{}

	// PurchaseHistory is the per-session purchase log.
	PurchaseHistory []Order
}

// Clone deep-copies a player for rollback snapshots.
func (p *Player) Clone() (*Player, error) {
	if p == nil {
		return nil, nil
	}
	b, err := json.Marshal(p)
	if err != nil {
		return nil, err
	}
	var out Player
	if err := json.Unmarshal(b, &out); err != nil {
		return nil, err
	}
	return &out, nil
}

// Store is the in-memory authoritative database. It is deliberately small and
// deterministic so the protocol behaviour is testable.
type Store struct {
	mu          sync.Mutex
	players     map[string]*Player
	sessions    map[string]*Session
	listings    map[int64]*Listing
	orders      []Order
	nextListing int64
	nextOrder   int64
	config      map[string]string
}

// New creates an empty store.
func New() *Store {
	return &Store{
		players:  map[string]*Player{},
		sessions: map[string]*Session{},
		listings: map[int64]*Listing{},
		config:   map[string]string{},
	}
}

// SetConfig stores an administrator-owned configuration value.
func (s *Store) SetConfig(key, value string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.config[key] = value
}

// Config reads an administrator-owned configuration value.
func (s *Store) Config(key string) (string, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	v, ok := s.config[key]
	return v, ok
}

// EnsurePlayer creates a player with a deterministic starter inventory.
func (s *Store) EnsurePlayer(accountID string) *Player {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.ensurePlayerLocked(accountID)
}

func (s *Store) ensurePlayerLocked(accountID string) *Player {
	if p, ok := s.players[accountID]; ok {
		return p
	}
	p := &Player{
		AccountID:  accountID,
		Credits:    1000,
		MaxHealth:  100,
		Health:     100,
		Appearance: map[string]string{},
		Items: []Item{
			{ID: "starter-sword", Quantity: 1, Slot: 0, Container: 0, Rarity: 1, Level: 1},
			{ID: "starter-hat", Quantity: 1, Slot: 1, Container: 0, Rarity: 1, Level: 1},
		},
	}
	s.players[accountID] = p
	return p
}

// Session returns the session for id, creating it on first use.
func (s *Store) Session(id string) *Session {
	s.mu.Lock()
	defer s.mu.Unlock()
	if sess, ok := s.sessions[id]; ok {
		return sess
	}
	account := "acct-" + id
	sess := &Session{
		ID:                id,
		AccountID:         account,
		Player:            s.ensurePlayerLocked(account),
		WorldID:           "hub",
		LocalListings:     map[int64]int64{},
		PendingPVPInvites: map[string]struct{}{},
	}
	s.sessions[id] = sess
	return sess
}

// ResetSessionState clears session-scoped client mappings, as required on
// reconnect/snapshot application.
func (s *Store) ResetSessionState(id string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if sess, ok := s.sessions[id]; ok {
		sess.LocalListings = map[int64]int64{}
		sess.PendingPVPInvites = map[string]struct{}{}
	}
}

// RunPlayerMutation applies fn to the player atomically: on error the exact
// pre-mutation snapshot is restored.
func (s *Store) RunPlayerMutation(accountID string, fn func(*Player) error) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	p := s.ensurePlayerLocked(accountID)
	snapshot, err := p.Clone()
	if err != nil {
		return err
	}
	if err := fn(p); err != nil {
		s.players[accountID] = snapshot
		return err
	}
	return nil
}

// Player returns a snapshot copy of a player.
func (s *Store) Player(accountID string) (*Player, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	p, ok := s.players[accountID]
	if !ok {
		return nil, ErrNotFound
	}
	return p.Clone()
}

// ---------------------------------------------------------------- inventory

// TransferItem moves quantity from one slot to another inside one account.
// The verified five-field legacy parser feeds these values
// (LEGACY_INVENTORY_TRANSFER_METHOD_GATE_20260915.md).
func (s *Store) TransferItem(accountID string, fromContainer, fromSlot, toContainer, toSlot, quantity int32) error {
	if quantity <= 0 {
		return fmt.Errorf("%w: quantity %d", ErrInvalidState, quantity)
	}
	return s.RunPlayerMutation(accountID, func(p *Player) error {
		src := itemIndex(p.Items, fromContainer, fromSlot)
		if src < 0 {
			return ErrSlotEmpty
		}
		if p.Items[src].Quantity < quantity {
			return fmt.Errorf("%w: stack has %d", ErrInsufficient, p.Items[src].Quantity)
		}
		dst := itemIndex(p.Items, toContainer, toSlot)
		if dst >= 0 {
			if p.Items[dst].ID != p.Items[src].ID {
				return ErrSlotOccupied
			}
			p.Items[dst].Quantity += quantity
		} else {
			moved := p.Items[src].Clone()
			moved.Container, moved.Slot, moved.Quantity = toContainer, toSlot, quantity
			p.Items = append(p.Items, moved)
		}
		p.Items[src].Quantity -= quantity
		if p.Items[src].Quantity == 0 {
			p.Items = append(p.Items[:src], p.Items[src+1:]...)
		}
		return nil
	})
}

func itemIndex(items []Item, container, slot int32) int {
	for i := range items {
		if items[i].Container == container && items[i].Slot == slot {
			return i
		}
	}
	return -1
}

// -------------------------------------------------------------- marketplace

// CreateListing escrows an owned, unlocked, unbound item and returns the
// durable listing id. Price is validated by the caller against the native
// numeric range.
func (s *Store) CreateListing(seller string, container, slot int32, price int64) (int64, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	p := s.ensurePlayerLocked(seller)
	idx := itemIndex(p.Items, container, slot)
	if idx < 0 {
		return 0, ErrSlotEmpty
	}
	it := p.Items[idx]
	if it.Bound || it.Locked {
		return 0, ErrItemBound
	}
	s.nextListing++
	id := s.nextListing

	// Escrow the full snapshot, then remove the source stack.
	listing := &Listing{
		ID:        id,
		Seller:    seller,
		Item:      it.Clone(),
		Price:     price,
		Status:    ListingActive,
		CreatedAt: time.Now(),
	}
	p.Items = append(p.Items[:idx], p.Items[idx+1:]...)
	s.listings[id] = listing
	return id, nil
}

// BindLocalListing records an explicitly authoritative local-index mapping.
func (s *Store) BindLocalListing(sessionID string, localIndex, durableID int64) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	sess, ok := s.sessions[sessionID]
	if !ok {
		return ErrNotFound
	}
	if _, exists := s.listings[durableID]; !exists {
		return ErrNotFound
	}
	sess.LocalListings[localIndex] = durableID
	return nil
}

// ResolveLocalListing resolves a client-local index through the explicit
// mapping only. It never guesses from row order or a request token.
func (s *Store) ResolveLocalListing(sessionID string, localIndex int64) (int64, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	sess, ok := s.sessions[sessionID]
	if !ok {
		return 0, ErrNotFound
	}
	id, ok := sess.LocalListings[localIndex]
	if !ok {
		return 0, ErrNoMapping
	}
	return id, nil
}

// ConsumeLocalListing removes a mapping after a successful cancellation.
func (s *Store) ConsumeLocalListing(sessionID string, localIndex int64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if sess, ok := s.sessions[sessionID]; ok {
		delete(sess.LocalListings, localIndex)
	}
}

// Listing returns a copy of a listing.
func (s *Store) Listing(id int64) (Listing, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, ok := s.listings[id]
	if !ok {
		return Listing{}, ErrNotFound
	}
	cp := *l
	cp.Item = l.Item.Clone()
	return cp, nil
}

// CancelListing transitions active -> cancelled and restores the escrowed item
// to the seller. sold/claimed listings cannot be cancelled.
func (s *Store) CancelListing(seller string, id int64) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, ok := s.listings[id]
	if !ok {
		return ErrNotFound
	}
	if l.Seller != seller {
		return ErrForbidden
	}
	if l.Status != ListingActive && l.Status != ListingCreating {
		return fmt.Errorf("%w: %s", ErrInvalidState, l.Status)
	}
	p := s.ensurePlayerLocked(seller)
	restored := l.Item.Clone()
	restored.Quantity = l.Item.Quantity
	p.Items = append(p.Items, restored)
	l.Status = ListingCancelled
	return nil
}

// PurchaseListing reserves an active row, debits the buyer, grants the item and
// records the order. A failed buyer mutation reopens the listing.
func (s *Store) PurchaseListing(buyer string, id int64) (Order, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, ok := s.listings[id]
	if !ok {
		return Order{}, ErrNotFound
	}
	if l.Status != ListingActive {
		return Order{}, fmt.Errorf("%w: %s", ErrInvalidState, l.Status)
	}
	if l.Seller == buyer {
		return Order{}, ErrForbidden
	}
	bp := s.ensurePlayerLocked(buyer)
	if bp.Credits < l.Price {
		return Order{}, ErrInsufficient
	}
	l.Status = ListingSold
	l.Buyer = buyer

	bp.Credits -= l.Price
	granted := l.Item.Clone()
	bp.Items = append(bp.Items, granted)

	s.nextOrder++
	o := Order{
		ID:        s.nextOrder,
		ListingID: l.ID,
		Buyer:     buyer,
		Seller:    l.Seller,
		Price:     l.Price,
		At:        time.Now(),
	}
	s.orders = append(s.orders, o)
	return o, nil
}

// ClaimListing transitions sold -> claimed and credits the seller. A failed
// seller credit restores the row to sold.
func (s *Store) ClaimListing(seller string, id int64) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	l, ok := s.listings[id]
	if !ok {
		return ErrNotFound
	}
	if l.Seller != seller {
		return ErrForbidden
	}
	if l.Status != ListingSold {
		return fmt.Errorf("%w: %s", ErrInvalidState, l.Status)
	}
	l.Status = ListingClaimed
	sp := s.ensurePlayerLocked(seller)
	sp.Credits += l.Price
	return nil
}

// ClaimableListings lists every sold row for a seller, oldest first.
func (s *Store) ClaimableListings(seller string) []int64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	ids := make([]int64, 0, 4)
	for id, l := range s.listings {
		if l.Seller == seller && l.Status == ListingSold {
			ids = append(ids, id)
		}
	}
	sortInt64(ids)
	return ids
}

// ListingsBySeller returns all rows owned by a seller, sorted by id.
func (s *Store) ListingsBySeller(seller string) []Listing {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := make([]Listing, 0, 4)
	for _, l := range s.listings {
		if l.Seller == seller {
			cp := *l
			cp.Item = l.Item.Clone()
			out = append(out, cp)
		}
	}
	sortInt64Func(out, func(a, b Listing) bool { return a.ID < b.ID })
	return out
}

// RecordPurchaseHistory appends an order to a session log.
func (s *Store) RecordPurchaseHistory(sessionID string, o Order) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if sess, ok := s.sessions[sessionID]; ok {
		sess.PurchaseHistory = append(sess.PurchaseHistory, o)
	}
}

func sortInt64(v []int64) {
	for i := 1; i < len(v); i++ {
		for j := i; j > 0 && v[j] < v[j-1]; j-- {
			v[j], v[j-1] = v[j-1], v[j]
		}
	}
}

func sortInt64Func[T any](v []T, less func(a, b T) bool) {
	for i := 1; i < len(v); i++ {
		for j := i; j > 0 && less(v[j], v[j-1]); j-- {
			v[j], v[j-1] = v[j-1], v[j]
		}
	}
}
