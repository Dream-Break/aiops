import React, { useEffect, useRef } from "react";
import * as echarts from "echarts";

interface OpsChartProps {
  option: echarts.EChartsOption;
  height?: number | string;
  onBarClick?: (params: { name: string; seriesName?: string; dataIndex: number }) => void;
}

export const OpsChart: React.FC<OpsChartProps> = ({ option, height = 260, onBarClick }) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const instance = echarts.init(el);
    chartRef.current = instance;

    const ro = new ResizeObserver(() => {
      instance.resize();
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      instance.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    const instance = chartRef.current;
    if (!instance) return;
    instance.setOption(option, { notMerge: true, lazyUpdate: true });
  }, [option]);

  useEffect(() => {
    const instance = chartRef.current;
    if (!instance || !onBarClick) return;
    const handler = (params: unknown) => {
      const p = params as { name?: string; seriesName?: string; dataIndex?: number };
      onBarClick({
        name: String(p.name ?? ""),
        seriesName: p.seriesName,
        dataIndex: Number(p.dataIndex ?? 0),
      });
    };
    instance.on("click", handler);
    return () => {
      instance.off("click", handler);
    };
  }, [onBarClick]);

  return <div ref={containerRef} style={{ width: "100%", height }} />;
};
