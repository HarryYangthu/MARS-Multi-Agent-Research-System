import { useEffect, useRef, useState } from "react";
import {
  workbench,
  type MemoryExperiment,
  type MemoryPage,
} from "../workbench";
import { usePrefs, useT } from "../prefs";
import { ErrorNote } from "./ui";
import { ExperimentCard } from "./ExperimentMemory";
import { formatNumber } from "../experimentTable";

interface Summary {
  text: string;
  count?: number;
  direction_count?: number;
  external_count?: number;
  counts?: { category: Record<string, number> };
  best?: {
    metric: string;
    value: number;
    experiment: string;
    external?: boolean;
    conditions_text?: string;
    conditions_text_en?: string;
  }[];
  metrics?: {
    metric: string;
    median: number;
    conditions_text?: string;
    conditions_text_en?: string;
    min: { value: number; experiment: string };
    max: { value: number; experiment: string };
  }[];
  conclusions?: {
    experiment: string;
    external?: boolean;
    conclusion: {
      category: string;
      text: string;
      scope: string;
      caveats: string | string[];
    };
  }[];
}
interface ParameterValue {
  value: unknown;
  metric: string;
  median_worse_by: number;
  worst_worse_by: number;
  experiment: string;
  median_experiments?: string[];
  conditions_text?: string;
  conditions_text_en?: string;
  external: boolean;
}
interface ParameterRow {
  parameter: string;
  values: ParameterValue[];
  next_value_offset: number | null;
}
interface Parameters {
  rows: ParameterRow[];
  next_offset: number | null;
  offset: number;
  total: number;
}
interface MemoryObject {
  url?: string; retrieved_at?: number; confirmed_by?: string; confirmed_at?: number; reading?: unknown; sections?: unknown; uses?: unknown;
  object_id: string;
  kind: string;
  content: string;
  source: string;
  status?: string;
  status_override?: string | null;
  conclusion?: { scope: string };
  components?: string[];
  experiment_ids?: string[];
}
const EMPTY = { items: [], total: 0, offset: 0, limit: 24, next_offset: null };

export function MemoryView({ memoryPath }: { memoryPath?: string } = {}) {
  const t = useT();
  const { lang } = usePrefs();
  const [index, setIndex] = useState<Summary | null>(null);
  const [global, setGlobal] = useState<Summary | null>(null);
  const [directions, setDirections] =
    useState<MemoryPage<{ direction: string; count: number }>>(EMPTY);
  const [directionOffset, setDirectionOffset] = useState(0);
  const [direction, setDirection] = useState("");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [parameters, setParameters] = useState<Parameters | null>(null);
  const [parameterOffset, setParameterOffset] = useState(0);
  const [selected, setSelected] = useState<MemoryExperiment[]>([]);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [maintenanceOpened, setMaintenanceOpened] = useState(false);
  const previewPanel = useRef<HTMLDivElement>(null);
  const previewRequest = useRef(0);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let alive = true;
    Promise.all([
      workbench.memoryRead<Summary>("index"),
      workbench.memoryRead<Summary>("global"),
    ]).then(
      ([i, g]) => {
        if (alive) {
          setIndex(i);
          setGlobal(g);
        }
      },
      (e: Error) => alive && setError(e.message),
    );
    return () => {
      alive = false;
    };
  }, [revision]);
  useEffect(() => {
    let alive = true;
    workbench.memoryRead<MemoryPage<{ direction: string; count: number }>>("directions", { offset: directionOffset }).then(
      (page) => {
        if (!alive) return;
        setDirections(page);
        setDirection(value => page.items.some(item => item.direction === value) ? value : page.items[0]?.direction ?? "");
      },
      (e: Error) => alive && setError(e.message),
    );
    return () => { alive = false; };
  }, [revision, directionOffset]);
  useEffect(() => {
    if (!direction) return;
    let alive = true;
    Promise.all([
      workbench.memoryRead<Summary>("direction", { direction }),
      workbench.memoryRead<Parameters>("parameters", {
        direction,
        offset: parameterOffset,
      }),
    ]).then(
      ([s, p]) => {
        if (alive) {
          setSummary(s);
          setParameters(p);
        }
      },
      (e: Error) => alive && setError(e.message),
    );
    return () => {
      alive = false;
    };
  }, [direction, parameterOffset, revision]);
  useEffect(() => {
    if (selected.length || previewError) previewPanel.current?.scrollIntoView({ block: "nearest" });
  }, [selected, previewError]);
  const openExperiment = async (reference: string | string[]) => {
    const request = ++previewRequest.current;
    setSelected([]);
    setPreviewError("");
    setPreviewBusy(true);
    try {
      const ids = Array.isArray(reference) ? reference : [reference];
      const records = await Promise.all(
        ids.map((id) =>
          workbench.memoryRead<
            MemoryExperiment & { results: { evaluation_count: number } }
          >("record", { id }),
        ),
      );
      if (request !== previewRequest.current) return;
      setSelected(
        records.map((record) => ({
          ...record,
          evaluation_count: record.results?.evaluation_count ?? record.evaluation_count,
        })),
      );
    } catch (e) {
      if (request === previewRequest.current) setPreviewError((e as Error).message);
    } finally {
      if (request === previewRequest.current) setPreviewBusy(false);
    }
  };
  const closePreview = () => {
    previewRequest.current++;
    setPreviewBusy(false);
    setPreviewError("");
    setSelected([]);
  };
  const selectDirection = (value: string) => {
    setDirection(value);
    setParameterOffset(0);
    setSummary(null);
    setParameters(null);
  };
  const pageDirections = (offset: number) => {
    selectDirection("");
    setDirectionOffset(offset);
  };
  const pageValues = async (row: ParameterRow) => {
    try {
      const next = await workbench.memoryRead<Parameters>("parameters", {
        direction,
        id: row.parameter,
        value_offset: row.next_value_offset!,
      });
      const replacement = next.rows[0];
      if (!replacement) return;
      setParameters(
        (old) =>
          old?.rows.includes(row) ? {
            ...old,
            rows: old.rows.map((item) =>
              item === row ? replacement : item,
            ),
          } : old,
      );
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <div className="stack memory-view">
      {error && <ErrorNote error={error} />}
      <div className="memory-overview-grid">
        <section className="card stack memory-summary-panel">
          <h2>{t({ zh: "全局摘要", en: "Global summary" })}</h2>
          <dl className="memory-stats">
            {([
              [{ zh: "实验记录", en: "Experiments" }, global?.count],
              [{ zh: "研究方向", en: "Research directions" }, global?.direction_count],
              [{ zh: "外部实验", en: "External experiments" }, global?.external_count],
            ] as const).map(([label, value]) => <div key={label.en}><dt>{t(label)}</dt><dd>{value ?? "—"}</dd></div>)}
          </dl>
          <details className="memory-disclosure">
            <summary>{t({ zh: "全局观测与评测条件", en: "Global observations and evaluation conditions" })}</summary>
            <MemorySummary summary={global} onOpen={openExperiment} showTotals={false} />
          </details>
        </section>
        <section className="card stack memory-source-panel">
          <h2>{t({ zh: "绑定的知识库", en: "Linked knowledge library" })}</h2>
          {memoryPath ? <code className="memory-library-path" title={memoryPath}>{memoryPath}</code>
            : <p className="muted small">{t({ zh: "项目尚未绑定知识库", en: "No knowledge library linked to this project" })}</p>}
          <div className="actions">
            {memoryPath && <a className="small" href="#/files?tab=library">{t("查看知识库")}</a>}
            <a className="small" href="#/files?tab=insights">{t("查看经验")}</a>
            <a className="small" href="#/project/settings">{t({ zh: "项目设置", en: "Project settings" })}</a>
          </div>
          <details className="memory-disclosure">
            <summary>{t({ zh: "实验记忆索引", en: "Experiment memory index" })}</summary>
            <pre className="artifact-text">{index?.text}</pre>
          </details>
        </section>
      </div>
      {(previewBusy || previewError || selected.length > 0) && <div className="card stack memory-preview" ref={previewPanel}>
        <div className="section-head"><h2>{t({ zh: "实验预览", en: "Experiment preview" })}</h2>
          <button type="button" onClick={closePreview}>{t({ zh: "关闭预览", en: "Close preview" })}</button></div>
        {previewBusy && <p className="muted small" role="status">{t("正在读取…")}</p>}
        {previewError && <ErrorNote error={previewError} />}
        {selected.map((item) => <ExperimentCard key={item.id} item={item} />)}
      </div>}
      <section className="card stack memory-direction-panel">
        <div className="section-head memory-toolbar">
          <h2>{t({ zh: "实验记忆", en: "Experiment memory" })}</h2>
          {!!directions.items.length && <div className="actions">
            <select aria-label={t({ zh: "研究方向", en: "Research directions" })} value={direction} onChange={e => selectDirection(e.target.value)}>
              {directions.items.map(item => <option key={item.direction} value={item.direction}>{item.direction} · {item.count}</option>)}
            </select>
            {(directionOffset > 0 || directions.next_offset != null) && <>
              <button type="button" disabled={!directionOffset} onClick={() => pageDirections(Math.max(0, directionOffset - 24))}>{t("上一页")}</button>
              <button type="button" disabled={directions.next_offset == null} onClick={() => pageDirections(directions.next_offset!)}>{t("下一页")}</button>
            </>}
          </div>}
        </div>
        {!direction && <p className="small muted">{t({ zh: "暂无可选研究方向", en: "No research directions available" })}</p>}
        {direction && <>
        <details className="memory-disclosure">
          <summary>{t({ zh: "方向摘要", en: "Direction summary" })}</summary>
          <MemorySummary summary={summary} onOpen={openExperiment} />
        </details>
        <h3>{t({ zh: "参数响应表", en: "Parameter responses" })}</h3>
        {!parameters ? <p className="small muted" role="status">{t("正在读取…")}</p>
          : !parameters.rows?.some(row => row.values.length) ? <p className="small muted">{t({ zh: "本方向暂无参数响应记录", en: "No parameter responses for this direction" })}</p>
          : <div className="table-wrap">
          <table>
            <thead>
              <tr>
                {[
                  { zh: "配置项", en: "Parameter" },
                  { zh: "值", en: "Value" },
                  { zh: "指标", en: "Metric" },
                  { zh: "条件", en: "Conditions" },
                  { zh: "劣化中位", en: "Median degradation" },
                  { zh: "最差劣化", en: "Worst degradation" },
                  { zh: "来源", en: "Source" },
                ].map((label) => (
                  <th key={label.en}>{t(label)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {parameters?.rows.flatMap((row) =>
                row.values.map((value, i) => (
                  <tr key={`${row.parameter}-${i}`}>
                    <td>{row.parameter}</td>
                    <td>
                      <button
                        onClick={() => void openExperiment(value.experiment)}
                      >
                        {JSON.stringify(value.value)}
                      </button>
                    </td>
                    <td>{value.metric}</td>
                    <td>
                      {lang === "en"
                        ? (value.conditions_text_en ?? value.conditions_text)
                        : value.conditions_text}
                    </td>
                    <td>
                      <button
                        onClick={() =>
                          void openExperiment(
                            value.median_experiments?.length
                              ? value.median_experiments
                              : value.experiment,
                          )
                        }
                      >
                        {formatNumber(value.median_worse_by)}
                      </button>
                    </td>
                    <td>
                      <button
                        onClick={() => void openExperiment(value.experiment)}
                      >
                        {formatNumber(value.worst_worse_by)}
                      </button>
                    </td>
                    <td>
                      {value.external
                        ? t({ zh: "外部", en: "External" })
                        : t({ zh: "内部", en: "Internal" })}
                    </td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
        </div>}
        {(parameterOffset > 0 || parameters?.next_offset != null || parameters?.rows.some(row => row.next_value_offset != null)) && <div className="actions">
          {parameters?.rows
            .filter((row) => row.next_value_offset !== null)
            .map((row) => (
              <button key={row.parameter} onClick={() => void pageValues(row)}>
                {row.parameter} · {t("下一页")}
              </button>
            ))}
          <button
            disabled={!parameterOffset}
            onClick={() =>
              setParameterOffset(Math.max(0, parameterOffset - 24))
            }
          >
            {t("上一页")}
          </button>
          <button
            disabled={parameters?.next_offset == null}
            onClick={() => setParameterOffset(parameters!.next_offset!)}
          >
            {t("下一页")}
          </button>
        </div>}
        </>}
      </section>
      <MemoryObjects onChanged={() => setRevision((value) => value + 1)} />
      <details className="card memory-maintenance" onToggle={event => { if (event.currentTarget.open) setMaintenanceOpened(true); }}>
        <summary>{t({ zh: "记忆维护", en: "Memory maintenance" })}</summary>
        {maintenanceOpened && <div className="stack"><MemoryImport onImported={() => setRevision(value => value + 1)} /><MemoryQuotas /></div>}
      </details>
    </div>
  );
}

export function MemorySummary({
  summary,
  onOpen,
  showTotals = true,
}: {
  summary: Summary | null;
  onOpen: (id: string) => unknown;
  showTotals?: boolean;
}) {
  const t = useT();
  const { lang } = usePrefs();
  if (!summary)
    return <span role="status">{t({ zh: "正在读取", en: "Loading" })}</span>;
  if (summary.count === undefined) return <div>{summary.text}</div>;
  const categories: Record<string, { zh: string; en: string }> = {
    supported: { zh: "支持", en: "Supported" },
    refuted: { zh: "否定", en: "Refuted" },
    inconclusive: { zh: "无定论", en: "Inconclusive" },
    "": { zh: "待结论", en: "Pending conclusion" },
  };
  return (
    <div className="stack">
      <div className="actions">
        {showTotals && <span>
          {t({ zh: "实验", en: "Experiments" })} {summary.count}
        </span>}
        {showTotals && summary.direction_count !== undefined && (
          <span>
            {t({ zh: "方向", en: "Directions" })} {summary.direction_count}
          </span>
        )}
        {showTotals && <span>
          {t({ zh: "外部", en: "External" })} {summary.external_count ?? 0}
        </span>}
        {Object.entries(summary.counts?.category ?? {}).map(
          ([category, count]) => (
            <span key={category}>
              {t(categories[category] ?? category)} {count}
            </span>
          ),
        )}
      </div>
      {summary.best?.map((point) => (
        <div className="actions" key={point.experiment + point.metric}>
          <span>{t({ zh: "当前观测最优", en: "Best observation" })}</span>
          <span>
            {lang === "en"
              ? (point.conditions_text_en ?? point.conditions_text)
              : point.conditions_text}
          </span>
          <button onClick={() => void onOpen(point.experiment)}>
            {point.metric} {formatNumber(point.value)}
          </button>
          {point.external && (
            <span className="tag">{t({ zh: "外部", en: "External" })}</span>
          )}
        </div>
      ))}
      {summary.metrics?.map((point, index) => (
        <div className="actions" key={point.metric + index}>
          <span>
            {point.metric} · {t({ zh: "中位数", en: "Median" })}{" "}
            {formatNumber(point.median)}
          </span>
          <span>
            {lang === "en"
              ? (point.conditions_text_en ?? point.conditions_text)
              : point.conditions_text}
          </span>
          <span>{t({ zh: "范围", en: "Range" })}</span>
          <button onClick={() => void onOpen(point.min.experiment)}>
            {formatNumber(point.min.value)}
          </button>
          <span>–</span>
          <button onClick={() => void onOpen(point.max.experiment)}>
            {formatNumber(point.max.value)}
          </button>
        </div>
      ))}
      {summary.conclusions?.map((item) => (
        <article className="stack" key={item.experiment}>
          <div className="actions">
            <strong>
              {t(
                categories[item.conclusion.category] ??
                  item.conclusion.category,
              )}
            </strong>
            {item.external && (
              <span className="tag">{t({ zh: "外部", en: "External" })}</span>
            )}
          </div>
          <div>{item.conclusion.text}</div>
          {item.conclusion.scope && (
            <div>
              {t({ zh: "适用范围", en: "Scope" })} · {item.conclusion.scope}
            </div>
          )}
          {Boolean(item.conclusion.caveats?.length) && (
            <div>
              {t({ zh: "保留意见", en: "Caveats" })} ·{" "}
              {Array.isArray(item.conclusion.caveats)
                ? item.conclusion.caveats.join(" · ")
                : item.conclusion.caveats}
            </div>
          )}
          <button onClick={() => void onOpen(item.experiment)}>
            {t({ zh: "查看实验", en: "View experiment" })}
          </button>
        </article>
      ))}
    </div>
  );
}

export function MemoryQuotas() {
  const t = useT();
  const [quotas, setQuotas] = useState<Record<string, number>>({});
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    workbench.memorySettings().then(
      (value) => setQuotas(value.quotas),
      (e: Error) => setError(e.message),
    );
  }, []);
  const labels: Record<string, { zh: string; en: string }> = {
    director: { zh: "主控索引", en: "Director index" },
    analysis: { zh: "分析", en: "Analysis" },
    proposal: { zh: "提案", en: "Proposal" },
    critique: { zh: "质询", en: "Critique" },
    review: { zh: "评审", en: "Review" },
    coding: { zh: "写代码", en: "Coding" },
    screening: { zh: "筛选", en: "Screening" },
    validation: { zh: "验证", en: "Validation" },
    summary: { zh: "总结", en: "Summary" },
  };
  const save = async () => {
    try {
      await workbench.memorySettings({ quotas });
      setSaved(true);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <details className="card stack">
      <summary>
        {t({ zh: "项目记忆配额", en: "Project memory quotas" })}
      </summary>
      <div className="target-grid">
        {Object.entries(quotas).map(([stage, quota]) => (
          <label key={stage}>
            {t(labels[stage] ?? stage)}
            <input
              type="number"
              min={0}
              max={100000}
              value={quota}
              onChange={(e) => {
                setQuotas({ ...quotas, [stage]: Number(e.target.value) });
                setSaved(false);
              }}
            />
          </label>
        ))}
      </div>
      <button onClick={() => void save()}>{t("保存")}</button>
      {saved && <span role="status">{t({ zh: "已保存", en: "Saved" })}</span>}
      {error && <ErrorNote error={error} />}
    </details>
  );
}

export function MemoryImport({ onImported }: { onImported: () => void }) {
  const t = useT();
  const [manifest, setManifest] = useState("");
  const [result, setResult] = useState<{
    added: number;
    skipped: number;
    conflicts: number;
  } | null>(null);
  const [preview, setPreview] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const run = async (dry: boolean) => {
    setBusy(dry ? "preview" : "import");
    setPreview("");
    try {
      setResult(await workbench.importMemory(manifest, dry));
      setPreview(dry ? manifest : "");
      setError("");
      if (!dry) onImported();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  return (
    <section className="card stack" aria-busy={Boolean(busy)}>
      <h2>{t({ zh: "导入记忆", en: "Import memory" })}</h2>
      <label>
        {t({ zh: "清单文件", en: "Manifest file" })}
        <input
          type="file"
          accept=".json,.yaml,.yml"
          disabled={Boolean(busy)}
          onChange={async (e) => {
            const file = e.target.files?.[0];
            if (file) {
              setManifest(await file.text());
              setPreview("");
              setResult(null);
            }
          }}
        />
      </label>
      <label>
        {t({ zh: "清单或路径", en: "Manifest or path" })}
        <textarea
          value={manifest}
          disabled={Boolean(busy)}
          onChange={(e) => {
            setManifest(e.target.value);
            setPreview("");
            setResult(null);
          }}
        />
      </label>
      <div className="actions">
        <button
          disabled={Boolean(busy) || !manifest.trim()}
          onClick={() => void run(true)}
        >
          {t(
            busy === "preview"
              ? { zh: "正在预览", en: "Previewing" }
              : { zh: "预览", en: "Preview" },
          )}
        </button>
        <button
          className="primary"
          disabled={Boolean(busy) || !preview || preview !== manifest}
          onClick={() => void run(false)}
        >
          {t(
            busy === "import"
              ? { zh: "正在导入", en: "Importing" }
              : { zh: "导入", en: "Import" },
          )}
        </button>
      </div>
      {result && (
        <div role="status">
          {t({ zh: "新增", en: "Added" })} {result.added} ·{" "}
          {t({ zh: "跳过", en: "Skipped" })} {result.skipped} ·{" "}
          {t({ zh: "冲突", en: "Conflicts" })} {result.conflicts}
        </div>
      )}
      {error && <ErrorNote error={error} />}
    </section>
  );
}

export function MemoryObjects({ onChanged }: { onChanged: () => void }) {
  const t = useT();
  const [kind, setKind] = useState("hypothesis");
  const [content, setContent] = useState("");
  const [basis, setBasis] = useState("");
  const [scope, setScope] = useState("");
  const [fingerprint, setFingerprint] = useState("");
  const [reason, setReason] = useState("");
  const [priority, setPriority] = useState("0");
  const [benefit, setBenefit] = useState("");
  const [cost, setCost] = useState("");
  const [risk, setRisk] = useState("");
  const [components, setComponents] = useState("");
  const [source, setSource] = useState("manual");
  const [page, setPage] = useState<MemoryPage<MemoryObject>>(EMPTY);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [readError, setReadError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let alive = true;
    setLoading(true);
    setReadError("");
    workbench
      .memoryRead<MemoryPage<MemoryObject>>("objects", { kind, offset, ...(query ? { text: query } : {}) })
      .then(
        (value) => {
          if (!alive) return;
          setPage(value);
          setLoading(false);
        },
        (e: Error) => {
          if (!alive) return;
          setReadError(e.message);
          setLoading(false);
        },
      );
    return () => {
      alive = false;
    };
  }, [kind, offset, query, revision]);
  const save = async () => {
    const payload = {
      source,
      content,
      basis,
      components: components
        .split(",")
        .map((value) => value.trim())
        .filter(Boolean),
      ...(kind === "refutation"
        ? {
            condition_fingerprint: fingerprint,
            conclusion: { scope, caveats: [] },
          }
        : {}),
      ...(kind === "direction"
        ? {
            priority: Number(priority),
            expected_benefit: benefit,
            validation_cost: cost,
            risk,
          }
        : {}),
    };
    try {
      await workbench.writeMemoryObject(kind, payload, reason);
      setContent("");
      setRevision((value) => value + 1);
      setError("");
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const override = async (item: MemoryObject, status: string) => {
    try {
      const updated = await workbench.writeMemoryObject(
        "hypothesis",
        { status_override: status || null },
        reason,
        item.object_id,
      );
      setPage((current) => ({
        ...current,
        items: current.items.map((record) =>
          record.object_id === item.object_id
            ? { ...record, ...updated }
            : record,
        ),
      }));
      setRevision((value) => value + 1);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <section className="card stack memory-objects">
      <h2>{t({ zh: "研究条目", en: "Research entries" })}</h2>
      <div className="memory-object-tools">
        <select
          aria-label={t({ zh: "条目类型", en: "Entry type" })}
          value={kind}
          onChange={(e) => {
            setKind(e.target.value);
            setOffset(0);
          }}
        >
          {[
            ["hypothesis", { zh: "假设", en: "Hypotheses" }],
            ["refutation", { zh: "否定结论", en: "Refutations" }],
            ["direction", { zh: "候选方向", en: "Candidate directions" }],
            ["insight", { zh: "经验", en: "Insights" }],
            ["literature", { zh: "文献库", en: "Literature" }],
            ["decision", { zh: "纪要与决定", en: "Minutes and decisions" }],
          ].map(([value, label]) => (
            <option key={String(value)} value={String(value)}>
              {t(label as { zh: string; en: string })}
            </option>
          ))}
        </select>
        <form className="memory-search" role="search" onSubmit={event => {
          event.preventDefault();
          setQuery(search.trim());
          setOffset(0);
        }}>
          <input type="search" aria-label={t({ zh: "搜索研究条目", en: "Search research entries" })}
            placeholder={t({ zh: "搜索当前类型", en: "Search this entry type" })}
            value={search} onChange={event => setSearch(event.target.value)} />
          <button type="submit">{t({ zh: "搜索", en: "Search" })}</button>
          {query && <button type="button" onClick={() => { setSearch(""); setQuery(""); setOffset(0); }}>
            {t({ zh: "清除搜索", en: "Clear search" })}
          </button>}
        </form>
      </div>
      {loading && <p className="small muted" role="status">{t("正在读取…")}</p>}
      {readError && <ErrorNote error={readError} />}
      {!loading && !readError && (page.total
        ? <p className="small muted" role="status">{t({ zh: "条目", en: "Entries" })} {(page.offset ?? offset) + 1}–{(page.offset ?? offset) + page.items.length} / {page.total}</p>
        : <p className="small muted" role="status">{t(query ? { zh: "没有匹配的条目", en: "No matching entries" } : { zh: "暂无条目", en: "No entries yet" })}</p>)}
      {!loading && !readError && page.items.map((item) => (
        <article key={item.object_id} className="stack memory-object-row">
          <div className="memory-object-content">{item.content}</div>
          {item.url && <a href={item.url} target="_blank" rel="noreferrer">{item.url}</a>}
          {item.retrieved_at && <span>{t({ zh: "获取时间", en: "Retrieved" })} · {new Date(item.retrieved_at * 1000).toLocaleString()}</span>}
          {item.confirmed_by && <span>{item.confirmed_by} · {item.confirmed_at ? new Date(item.confirmed_at * 1000).toLocaleString() : "—"}</span>}
          {Boolean(item.sections || item.uses || item.reading) && <details><summary>{t("记录")}</summary><pre>{JSON.stringify({ sections: item.sections, uses: item.uses, reading: item.reading }, null, 2)}</pre></details>}
          <div className="memory-object-meta">
          <span className="small muted">
            {t({
              zh:
                (
                  {
                    external: "外部",
                    manual: "人工",
                    proposal: "提案",
                    discussion: "讨论",
                  } as Record<string, string>
                )[item.source] ?? item.source,
              en: item.source,
            })}{" "}
            {item.status && <> · {t({
              zh:
                (
                  {
                    pending: "待验证",
                    supported: "支持",
                    refuted: "否定",
                    inconclusive: "无定论",
                  } as Record<string, string>
                )[item.status ?? ""] ?? "",
              en: item.status ?? "",
            })}</>}
          </span>
          {item.status_override && (
            <span className="tag">
              {t({ zh: "人工覆盖", en: "Manually overridden" })}
            </span>
          )}
          {kind === "hypothesis" && (
            <select
              aria-label={t({
                zh: "覆盖假设状态",
                en: "Override hypothesis status",
              })}
              value={item.status_override ?? ""}
              onChange={(e) => void override(item, e.target.value)}
              disabled={!reason.trim()}
            >
              <option value="">{t({ zh: "自动", en: "Automatic" })}</option>
              {[
                ["pending", "待验证"],
                ["supported", "支持"],
                ["refuted", "否定"],
                ["inconclusive", "无定论"],
              ].map(([value, label]) => (
                <option key={value} value={value}>
                  {t(label)}
                </option>
              ))}
            </select>
          )}
          </div>
          {item.conclusion?.scope && <span className="small muted">{item.conclusion.scope}</span>}
        </article>
      ))}
      {!loading && !readError && (offset > 0 || page.next_offset != null) && <div className="actions">
        <button
          disabled={!offset}
          onClick={() => setOffset(Math.max(0, offset - 24))}
        >
          {t("上一页")}
        </button>
        <button
          disabled={page.next_offset === null}
          onClick={() => setOffset(page.next_offset!)}
        >
          {t("下一页")}
        </button>
      </div>}
      {!['literature', 'decision'].includes(kind) && <details className="memory-disclosure memory-editor">
      <summary>{t({ zh: "新增与更正", en: "Add or correct an entry" })}</summary>
      <div className="stack">
      <label>
        {t({ zh: "来源", en: "Source" })}
        <select value={source} onChange={(e) => setSource(e.target.value)}>
          <option value="manual">{t({ zh: "人工", en: "Manual" })}</option>
          <option value="external">{t({ zh: "外部", en: "External" })}</option>
        </select>
      </label>
      <label>
        {t({ zh: "内容", en: "Content" })}
        <textarea
          value={content}
          onChange={(e) => setContent(e.target.value)}
        />
      </label>
      <label>
        {t({ zh: "依据", en: "Basis" })}
        <textarea value={basis} onChange={(e) => setBasis(e.target.value)} />
      </label>
      <label>
        {t("部件")}
        <input
          value={components}
          onChange={(e) => setComponents(e.target.value)}
        />
      </label>
      {kind === "refutation" && (
        <>
          <label>
            {t({ zh: "条件指纹", en: "Condition fingerprint" })}
            <input
              value={fingerprint}
              onChange={(e) => setFingerprint(e.target.value)}
            />
          </label>
          <label>
            {t({ zh: "适用范围", en: "Scope" })}
            <textarea
              value={scope}
              onChange={(e) => setScope(e.target.value)}
            />
          </label>
        </>
      )}
      {kind === "direction" && (
        <>
          <label>
            {t({ zh: "优先级", en: "Priority" })}
            <input
              type="number"
              value={priority}
              onChange={(e) => setPriority(e.target.value)}
            />
          </label>
          <label>
            {t({ zh: "预期收益", en: "Expected benefit" })}
            <input
              value={benefit}
              onChange={(e) => setBenefit(e.target.value)}
            />
          </label>
          <label>
            {t({ zh: "验证成本", en: "Validation cost" })}
            <input value={cost} onChange={(e) => setCost(e.target.value)} />
          </label>
          <label>
            {t({ zh: "风险", en: "Risk" })}
            <input value={risk} onChange={(e) => setRisk(e.target.value)} />
          </label>
        </>
      )}
      <label>
        {t({ zh: "更正理由", en: "Correction reason" })}
        <input value={reason} onChange={(e) => setReason(e.target.value)} />
      </label>
      <button
        disabled={
          !content.trim() ||
          !reason.trim() ||
          (kind === "refutation" && (!scope.trim() || !fingerprint.trim()))
        }
        onClick={() => void save()}
      >
        {t("添加")}
      </button>
      </div>
      </details>}
      {error && <ErrorNote error={error} />}
    </section>
  );
}
