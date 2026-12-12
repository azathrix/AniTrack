from fastapi import HTTPException


def row(value, exclude=()):
    return {column.name: getattr(value, column.name) for column in value.__table__.columns if column.name not in exclude}


def get(db, model, identity):
    found = db.get(model, identity)
    if not found:
        raise HTTPException(404, "记录不存在")
    return found
