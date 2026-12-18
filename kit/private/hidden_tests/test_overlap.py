from helpers import book, book_ok, conflicts, delete, make_room


def test_same_slot_conflicts():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T09:00", 60)
    assert conflicts(book(room, "2027-02-01T09:00", 60)) == [("2027-02-01", b1["id"])]


def test_partial_overlap_at_start():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T09:00", 60)
    assert conflicts(book(room, "2027-02-01T08:30", 60)) == [("2027-02-01", b1["id"])]


def test_partial_overlap_at_end():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T09:00", 60)
    assert conflicts(book(room, "2027-02-01T09:30", 60)) == [("2027-02-01", b1["id"])]


def test_new_booking_contains_existing():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T09:30", 30)
    assert conflicts(book(room, "2027-02-01T09:00", 120)) == [("2027-02-01", b1["id"])]


def test_new_booking_inside_existing():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T09:00", 120)
    assert conflicts(book(room, "2027-02-01T09:30", 30)) == [("2027-02-01", b1["id"])]


def test_one_occurrence_clashing_with_two_bookings_listed_twice():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T09:00", 60)
    b2 = book_ok(room, "2027-02-01T10:30", 30)
    got = conflicts(book(room, "2027-02-01T09:30", 90))
    assert got == sorted([("2027-02-01", b1["id"]), ("2027-02-01", b2["id"])])


def test_other_rooms_do_not_conflict():
    a, b = make_room("A"), make_room("B")
    book_ok(a, "2027-02-01T09:00", 60)
    book_ok(b, "2027-02-01T09:00", 60)


def test_slot_free_after_cancel():
    room = make_room()
    b1 = book_ok(room, "2027-02-01T09:00", 60)
    assert delete(f"/bookings/{b1['id']}").status_code == 204
    book_ok(room, "2027-02-01T09:00", 60)


def test_clash_judged_on_real_instants_when_clocks_go_back():
    # 2027-10-31 London: 01:00 BST (00:00Z) for 60 min ends at 01:00 GMT (01:00Z).
    room = make_room()
    b1 = book_ok(room, "2027-10-31T01:00", 60)
    # 01:30 means the first 01:30 (00:30Z), inside b1.
    assert conflicts(book(room, "2027-10-31T01:30", 30)) == [("2027-10-31", b1["id"])]
