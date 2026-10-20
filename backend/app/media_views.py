"""Small file projections for lists; retain the original probe data in storage."""
import json

from sqlalchemy import func, select

from .models import MediaFile


def file_summaries(db, query):
    streams = func.json_each(MediaFile.media_info, "$.streams").table_valued("value")
    video = func.json_object("codec_type", "video", "width", func.json_extract(streams.c.value, "$.width"),
                            "height", func.json_extract(streams.c.value, "$.height"))
    videos = select(func.json_group_array(video)).select_from(streams).where(
        func.json_extract(streams.c.value, "$.codec_type") == "video").correlate(MediaFile).scalar_subquery()
    columns = [column for column in MediaFile.__table__.columns if column.name != "media_info"]
    return [{**item, "media_info": {"streams": json.loads(item["media_info"] or "[]")}}
            for item in db.execute(query.with_only_columns(*columns, videos.label("media_info"))).mappings()]
