from web import released_state as rs


def test_add_poll_unions_released_and_latest():
    st = rs.DayState(date="2026-07-08", released=set(), polls=[])
    st.add_poll(rs.PollRecord("0910", ["w1"], ["o1", "o2"], "/p/0910.pdf", 1, "t0"))
    st.add_poll(rs.PollRecord("1010", ["w2"], ["o3"], "/p/1010.pdf", 1, "t1"))
    assert st.released == {"o1", "o2", "o3"}
    assert st.latest().poll == "1010"


def test_round_trip(tmp_path):
    st = rs.DayState(date="2026-07-08", released={"o1"}, polls=[
        rs.PollRecord("0910", ["w1"], ["o1"], "/p/0910.pdf", 1, "t0")])
    rs.save(tmp_path, st)
    back = rs.load(tmp_path, "2026-07-08")
    assert back.released == {"o1"}
    assert back.polls[0].wave_ids == ["w1"]


def test_load_absent_is_empty(tmp_path):
    st = rs.load(tmp_path, "2026-07-08")
    assert st.released == set() and st.polls == [] and st.latest() is None
