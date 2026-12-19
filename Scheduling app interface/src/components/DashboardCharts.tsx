import { useEffect, useId, useRef, useState, type ReactNode } from "react"

import { Factory, TrendingUp } from "lucide-react"

import type { WorkstationData } from "../data"

import { algorithmSettings } from "../algorithmSettings"

import "./dashboard-charts.css"

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value)

const number = (value: number) =>
  value.toLocaleString("en-US", {
    minimumFractionDigits: 2,

    maximumFractionDigits: 2,
  })

export function WorkstationUtilizationChart({
  resources,

  accepted,
}: {
  resources: WorkstationData[]

  accepted: boolean
}) {
  return (
    <section
      className="dashboard-chart-card"
      aria-labelledby="dashboard-utilization-title"
    >
      <header className="dashboard-chart-heading">
        <Factory size={21} aria-hidden="true" />
        <div>
          <h2 id="dashboard-utilization-title">
            Workstation Utilization <span>(Accepted plan)</span>
          </h2>
          <p>Planned load / saved available time. Not measured utilization.</p>
        </div>
      </header>
      <div className="dashboard-chart-body">
        <div className="utilization-rows">
          {resources.map((resource) => {
            const value =
              accepted && finite(resource.utilization)
                ? resource.utilization
                : null

            return (
              <div
                className="utilization-row"
                key={resource.id}
                title={`${resource.id}: ${
                  value === null
                    ? "Not available"
                    : number(value) + "% planned load"
                }`}
              >
                <span className="utilization-name">{resource.id}</span>
                <div
                  className="utilization-track"
                  role="meter"
                  aria-label={`${resource.id} planned utilization`}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={value ?? undefined}
                  aria-valuetext={
                    value === null ? "Not available" : number(value) + "%"
                  }
                >
                  <span
                    className="utilization-fill"
                    style={{ width: `${value ?? 0}%` }}
                  />
                  {value !== null && value > 0 && value < 1 && (
                    <span
                      className="utilization-small-marker"
                      aria-hidden="true"
                    />
                  )}
                </div>
                <span className="utilization-value">
                  {value === null ? "—" : number(value) + "%"}
                </span>
              </div>
            )
          })}
        </div>
        {resources.length ? (
          <>
            <div
              className="utilization-axis"
              aria-label="Utilization scale: 0 to 100 percent"
            >
              <span />
              <div>
                {[0, 20, 40, 60, 80, 100].map((tick) => (
                  <span key={tick}>{tick}%</span>
                ))}
              </div>
              <span />
            </div>
            <p className="dashboard-chart-note">
              Gold dot marks a nonzero value below 1%; bar lengths use the
              actual 0–100% scale.
            </p>
          </>
        ) : (
          <p className="dashboard-chart-empty">No resource data available.</p>
        )}
      </div>
    </section>
  )
}

export type HistoryPoint = {
  id: string

  value: unknown

  key?: string

  context: string

  label?: string

  summary?: string

  algorithm?: string

  settings?: Record<string, unknown>
}

// Rounded, data-derived bounds with headroom for the latest-point annotation.

function makespanScale(values: number[]) {
  if (!values.length) return { low: 0, high: 1, ticks: [0, 1] }

  const min = Math.min(...values),
    max = Math.max(...values)

  const span = max - min || Math.max(Math.abs(max) * 0.08, 1)

  const lower = Math.max(0, min - span * 0.12),
    upper = max + span * 0.12

  const rough = (upper - lower) / 4

  const magnitude = 10 ** Math.floor(Math.log10(rough))

  const step =
    ([1, 2, 2.5, 5, 10].find((n) => n * magnitude >= rough) || 10) * magnitude

  const low = Math.floor(lower / step) * step

  const high = Math.max(low + step, Math.ceil(upper / step) * step)

  const ticks = Array.from(
    { length: Math.round((high - low) / step) + 1 },
    (_, i) => low + i * step,
  )

  return { low, high, ticks }
}

export function MakespanHistoryChart({
  data,
  filter,
}: {
  data: HistoryPoint[]
  filter: ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)

  const [width, setWidth] = useState(500)

  const [active, setActive] = useState<number | null>(null)

  const gradient = "makespan-" + useId().replace(/:/g, "")

  useEffect(() => {
    const observer = new ResizeObserver((entries) =>
      setWidth(Math.max(240, Math.round(entries[0].contentRect.width))),
    )

    if (ref.current) observer.observe(ref.current)

    return () => observer.disconnect()
  }, [])

  useEffect(() => setActive(null), [data])

  const values = data.flatMap((point) =>
    finite(point.value) ? [point.value] : [],
  )

  const { low, high, ticks } = makespanScale(values)

  const formatTick = (value: number) =>
    value.toLocaleString("en-US", {
      maximumFractionDigits: high - low < 10 ? 2 : 0,
    })

  const left = Math.max(
    48,
    ...ticks.map((tick) => formatTick(tick).length * 6.5 + 12),
  )

  const right = width - 16,
    top = 38,
    bottom = 210

  const points = data.map((point, index) => ({
    ...point,

    x:
      data.length === 1
        ? (left + right) / 2
        : left + (index * (right - left)) / Math.max(1, data.length - 1),

    y: finite(point.value)
      ? bottom - ((point.value - low) / (high - low)) * (bottom - top)
      : null,
  }))

  // A chronological history, not a matched benchmark: only missing values break the line.

  const segments: typeof points[] = []

  points.forEach((point, index) => {
    if (point.y === null) return

    if (index > 0 && points[index - 1].y !== null)
      segments[segments.length - 1].push(point)
    else segments.push([point])
  })

  const latest = [...points].reverse().find((point) => point.y !== null)

  const latestLabel = latest ? number(latest.value as number) + " min" : ""

  const labelWidth = Math.min(width - 12, latestLabel.length * 7 + 18)

  const labelX = latest
    ? Math.max(6, Math.min(width - labelWidth - 6, latest.x - labelWidth / 2))
    : 0

  const labelY = latest ? Math.max(2, latest.y! - 36) : 0

  const focused = active === null ? null : points[active]

  const settings = focused
    ? (algorithmSettings[focused.algorithm || ""] || [])
        .flatMap(([key]) => {
          const value = focused.settings?.[key]

          return value == null
            ? []
            : [`${key.replace(/_/g, " ")}: ${String(value)}`]
        })
        .join(" ? ")
    : ""

  const xTicks = points.filter(
    (_, index) =>
      index % Math.max(1, Math.ceil(points.length / 6)) === 0 ||
      index === points.length - 1,
  )

  return (
    <section
      className="dashboard-chart-card makespan-history-card"
      aria-labelledby="dashboard-history-title"
    >
      <header className="dashboard-chart-heading">
        <TrendingUp size={20} aria-hidden="true" />
        <div>
          <h2 id="dashboard-history-title">Scheduling Performance</h2>
        </div>
        {filter}
      </header>
      <div className="dashboard-chart-body">
        <div
          ref={ref}
          className="makespan-chart"
          onMouseLeave={() => setActive(null)}
        >
          {values.length ? (
            <svg
              width="100%"
              height="100%"
              viewBox={`0 0 ${width} 240`}
              preserveAspectRatio="none"
              aria-label="Chronological makespan history in minutes"
            >
              <defs>
                <linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#FF8500" stopOpacity=".45" />
                  <stop offset="100%" stopColor="#FF8500" stopOpacity=".025" />
                </linearGradient>
              </defs>
              <text className="makespan-unit" x={left} y={14}>
                Makespan (min)
              </text>
              {ticks.map((tick) => {
                const y =
                  bottom - ((tick - low) / (high - low)) * (bottom - top)
                return (
                  <g key={tick}>
                    <line
                      x1={left}
                      x2={right}
                      y1={y}
                      y2={y}
                      stroke="#405168"
                      strokeOpacity=".42"
                    />
                    <text x={left - 9} y={y + 4} textAnchor="end">
                      {formatTick(tick)}
                    </text>
                  </g>
                )
              })}
              {xTicks.map((point) => (
                <line
                  key={point.id}
                  x1={point.x}
                  x2={point.x}
                  y1={top}
                  y2={bottom}
                  stroke="#405168"
                  strokeOpacity=".22"
                />
              ))}
              {segments
                .filter((segment) => segment.length > 1)
                .map((segment, index) => {
                  const line = segment
                    .map((point, i) => `${i ? "L" : "M"} ${point.x} ${point.y}`)
                    .join(" ")

                  return (
                    <g key={index}>
                      <path
                        className="makespan-area"
                        d={`${line} L ${segment[segment.length - 1].x} ${bottom} L ${segment[0].x} ${bottom} Z`}
                        fill={`url(#${gradient})`}
                      />
                      <path
                        className="makespan-line"
                        d={line}
                        fill="none"
                        stroke="#FF8500"
                        strokeWidth="2.75"
                        strokeLinejoin="round"
                        strokeLinecap="round"
                      />
                    </g>
                  )
                })}
              {points.map((point, index) =>
                point.y === null ? null : (
                  <g
                    key={point.id}
                    role="button"
                    tabIndex={0}
                    aria-label={`${point.label || point.id}: ${number(point.value as number)} minutes; ${point.context}`}
                    aria-describedby={
                      active === index ? gradient + "-tooltip" : undefined
                    }
                    onMouseEnter={() => setActive(index)}
                    onFocus={() => setActive(index)}
                    onBlur={() => setActive(null)}
                    onClick={() => setActive(index)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault()
                        setActive(index)
                      }
                    }}
                  >
                    <title>
                      {point.id +
                        "\n" +
                        (point.label || "") +
                        "\n" +
                        point.context}
                    </title>
                    <circle
                      cx={point.x}
                      cy={point.y}
                      r={12}
                      fill="transparent"
                    />
                    <circle
                      cx={point.x}
                      cy={point.y}
                      r={active === index ? 4.5 : 3.5}
                      fill="#FF8500"
                      stroke="#FFD5A6"
                      strokeWidth="1.1"
                    />
                  </g>
                ),
              )}
              {xTicks.map((point) => (
                <text
                  key={point.id}
                  x={point.x}
                  y={bottom + 22}
                  textAnchor="middle"
                >
                  R{points.indexOf(point) + 1}
                </text>
              ))}
              {latest && (
                <g
                  className="makespan-point-annotation"
                  aria-label={`Latest makespan: ${latestLabel}`}
                  pointerEvents="none"
                >
                  <path
                    d={`M ${Math.max(labelX + 7, Math.min(labelX + labelWidth - 7, latest.x)) - 5} ${labelY + 25} L ${latest.x} ${latest.y! - 6} L ${Math.max(labelX + 7, Math.min(labelX + labelWidth - 7, latest.x)) + 5} ${labelY + 25} Z`}
                    fill="#FFD09A"
                  />
                  <rect
                    x={labelX}
                    y={labelY}
                    width={labelWidth}
                    height={26}
                    rx={6}
                    fill="#FFD09A"
                  />
                  <text
                    x={labelX + labelWidth / 2}
                    y={labelY + 17}
                    textAnchor="middle"
                  >
                    {latestLabel}
                  </text>
                </g>
              )}
            </svg>
          ) : (
            <p className="dashboard-chart-empty">
              No makespan values available for this period.
            </p>
          )}
          {focused && focused.y !== null && (
            <div
              id={gradient + "-tooltip"}
              role="tooltip"
              className="makespan-tooltip"
            >
              <strong>{number(focused.value as number)} min</strong>
              <span>{focused.label || "Schedule"}</span>
              <span>Run ID: {focused.id}</span>
              <span>{focused.context}</span>
              {settings && <span>{settings}</span>}
              <span>Configuration: {focused.key || "Not recorded"}</span>
            </div>
          )}
        </div>
        <p className="dashboard-chart-note">
          Historical makespan across runs. Inputs and settings may differ.
        </p>
      </div>
    </section>
  )
}
