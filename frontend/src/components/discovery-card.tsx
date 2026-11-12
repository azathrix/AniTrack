import { Play } from "lucide-react";
import type { Row } from "../api";
import { Poster } from "./shared";

export function DiscoveryCard({ item, onOpen, onPlay }: { item: Row; onOpen: () => void; onPlay: () => void }) {
  const tentative = item.group_matches?.length > 0 && item.group_matches.every((m: Row) => m.candidate);
  return <article className="work-card source-result">
    <div className="poster-actions-wrap">
      <button className="work-cover source-card" aria-label={item.title} onClick={onOpen}>
        <Poster title={item.title} url={item.poster} />
        {item.rating > 0 && <span className="rating">★ {Number(item.rating).toFixed(1)}</span>}
        {item.work_id && <span className="cover-label">{item.provider === "bangumi" && item.kind === "tv" ? "本季已录入" : "已加入媒体库"}</span>}
        {!item.work_id && item.group_matches?.length > 0 && <span className="cover-label">{tentative ? "可能已录入" : "同作品已录入 · 待关联"}</span>}
      </button>
      <div className="poster-actions"><button onClick={onPlay}><Play size={14} />播放</button><button onClick={onOpen}>{item.work_id ? "详情" : item.group_matches?.length ? (tentative ? "确认关联" : "关联已有作品") : "录入"}</button></div>
    </div>
    <div className="work-caption"><button onClick={onOpen}><h3>{item.title}</h3></button>
      <p>{[item.year, item.rule_name || (item.provider === "tmdb" ? "TMDB" : "Bangumi")].filter(Boolean).join(" · ")}</p>
    </div>
  </article>;
}
