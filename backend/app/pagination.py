"""Work and season paging with independent group selection."""
import json
import math

from sqlalchemy import and_, func, or_, select

from .models import Work

PAGE_SIZE = 5
SEASON_SIZE = 20


def task_page(db, query, model, work_column, season_column, page, season_pages="{}"):
    try:
        requested = json.loads(season_pages)
        if (not isinstance(requested, dict) or len(requested) > 500 or any(
                not isinstance(k, str) or len(k) > 100 or type(v) is not int or v < 1 for k, v in requested.items())):
            raise ValueError()
    except (ValueError, TypeError) as exc:
        raise ValueError("季分页参数无效") from exc
    query, pagination = work_page(db, query, model, work_column, page)
    counts = db.execute(query.with_only_columns(work_column, season_column, func.count())
        .order_by(None).group_by(work_column, season_column)).all()
    titles = {w.id: w.title for w in db.scalars(select(Work).where(Work.id.in_([w for w, _, _ in counts if w])))}
    groups, windows = {}, []
    ranked = query.with_only_columns(model.id.label("task_id"), work_column.label("work_id"),
        season_column.label("season"), func.row_number().over(partition_by=(work_column, season_column),
            order_by=(model.created_at.desc(), model.id.desc())).label("rank")).order_by(None).subquery()
    for work_id, season, total in counts:
        key = f"{work_id or '_'}:{season if season is not None else '_'}"
        current = min(requested.get(key, 1), max(1, math.ceil(total / SEASON_SIZE)))
        group = groups.setdefault(work_id, {"work_id": work_id, "work_title": titles.get(work_id, ""),
            "total": 0, "seasons": []})
        group["total"] += total
        group["seasons"].append({"key": key, "season": season, "total": total, "page": current, "page_size": SEASON_SIZE})
        windows.append(and_(ranked.c.work_id == work_id, ranked.c.season == season,
            ranked.c.rank > (current - 1) * SEASON_SIZE, ranked.c.rank <= current * SEASON_SIZE))
    query = query.where(model.id.in_(select(ranked.c.task_id).where(or_(*windows)))) if windows else query.where(False)
    return query, {**pagination, "groups": list(groups.values())}


def task_selection(db, query, model, work_column, season_column, work_id, season):
    query = query.where(work_column == (work_id or None))
    if season:
        if season != "none" and (not season.isdecimal() or int(season) > 9999):
            raise ValueError("季号无效")
        query = query.where(season_column == (None if season == "none" else int(season)))
    return [{"id": identity, "work_id": work, "season": number, "state": state} for identity, work, number, state in
        db.execute(query.with_only_columns(model.id, work_column, season_column, model.state))]


def work_page(db, query, model, work_column, page):
    groups = query.with_only_columns(work_column.label("work_id"), func.max(model.created_at).label("latest"))\
        .order_by(None).group_by(work_column).subquery()
    total = db.scalar(select(func.count()).select_from(groups))
    page = min(page, max(1, math.ceil(total / PAGE_SIZE)))
    ids = list(db.scalars(select(groups.c.work_id).order_by(groups.c.latest.desc(), groups.c.work_id)
                         .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)))
    condition = work_column.in_([identity for identity in ids if identity is not None])
    if None in ids:
        condition = or_(condition, work_column.is_(None))
    return query.where(condition), {"page": page, "total_works": total, "page_size": PAGE_SIZE}


def group_rows(rows, page):
    if not page:
        return rows
    groups = {}
    for item in rows:
        key = item.get("work_id") or item.get("parsed", {}).get("folder_key") or item["id"]
        groups.setdefault(key, []).append(item)
    ordered = sorted(groups, key=lambda key: (groups[key][0].get("work_title", ""), key))
    page = min(page, max(1, math.ceil(len(ordered) / PAGE_SIZE)))
    selected = ordered[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    return {"items": [row for key in selected for row in groups[key]],
            "page": page, "total_works": len(ordered), "page_size": PAGE_SIZE}
