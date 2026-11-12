import { useEffect, useState } from 'react';
import { workbench, type ChartData, type ChartSpec } from './workbench';
export function usePreparedChart(initial: ChartSpec | null = null) {
  const [spec, setSpec] = useState<ChartSpec | null>(initial);
  const [data, setData] = useState<ChartData | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    let alive = true;
    setData(null); setError(''); setLoading(Boolean(spec));
    if (spec) workbench.prepare(spec).then((value) => alive && setData(value), (e: Error) => alive && setError(e.message))
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [spec]);
  return { spec, setSpec, data, error, loading };
}
