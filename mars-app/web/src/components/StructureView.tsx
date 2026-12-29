import { useEffect, useRef, useState } from 'react';
import { api, type Artifact, type ArtifactPreview } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';

let serial = 0;
export function MermaidView({ text }: { text: string }) {
  const target = useRef<HTMLDivElement>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let alive = true;
    setError('');
    if (target.current) target.current.replaceChildren();
    import('mermaid').then(async ({ default: mermaid }) => {
      mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', suppressErrorRendering: true, flowchart: { htmlLabels: false } });
      const result = await mermaid.render(`mars-diagram-${++serial}`, text);
      if (alive && target.current) target.current.innerHTML = result.svg;
    }).catch((e: Error) => alive && setError(e.message));
    return () => { alive = false; };
  }, [text]);
  return <div className="structure-view">{error && <ErrorNote error={error} />}<div ref={target} /></div>;
}

export function StructureView({ item, projectId }: { item: Artifact; projectId?: string }) {
  const t = useT();
  const [preview, setPreview] = useState<ArtifactPreview | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let alive = true; setPreview(null); setError('');
    api.artifactPreview(item.id, projectId).then((data) => alive && setPreview(data), (e: Error) => alive && setError(e.message));
    return () => { alive = false; };
  }, [item.id, projectId]);
  const src = api.artifactUrl(preview?.preview_id ?? item.id, false, projectId);
  return <div className="stack"><h2>{item.title}</h2>{error && <ErrorNote error={error} />}
    {preview?.format === 'mermaid' && <MermaidView text={preview.text ?? ''} />}
    {preview?.format === 'structure' && (preview.preview_id ? preview.preview_format === 'pdf' ? <iframe className="pdf-preview" title={item.title} src={src} /> : <img className="artifact-image" src={src} alt={item.title} /> : <span className="muted">{t('暂无预览')}</span>)}
    <a className="button" href={api.artifactUrl(item.id, true, projectId)} download>{t('下载')}</a>
  </div>;
}
