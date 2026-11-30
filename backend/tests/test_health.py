from sqlalchemy import text


def test_database_connects(db):
    assert db.execute(text("select 1")).scalar() == 1
