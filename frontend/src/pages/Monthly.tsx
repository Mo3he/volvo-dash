import { useState } from 'react'
import { Bar, Cell, Tooltip, YAxis } from 'recharts'
import { useLive, type Month } from '../api'
import { axis, Empty, split, StatsMode, Tile, Tip } from '../components'
import {
  bucketLabel, dash, day, dist, distValue, duration, efficiency, efficiencyUnit, efficiencyValue, kwh, money, monthName, temp,
} from '../format'
import { Bars } from './Stats'

type Key = Exclude<keyof NonNullable<Month['vs_previous']>, 'ac_kwh' | 'dc_kwh'>

/** How each figure's change reads. Works from both values, as mi/kWh is not linear. */
const CHANGE: Record<Key, (cur: number, old: number) => string> = {
  trips: (a, b) => signed(a - b, (v) => String(v)),
  distance_km: (a, b) => signed(a - b, (v) => dist(v, 0)),
  drive_seconds: (a, b) => signed(a - b, duration),
  used_kwh: (a, b) => signed(a - b, (v) => kwh(v, 0)),
  efficiency: (a, b) => signed(efficiencyValue(a) - efficiencyValue(b), (v) => `${v.toFixed(1)} ${efficiencyUnit()}`),
  charges: (a, b) => signed(a - b, (v) => String(v)),
  charged_kwh: (a, b) => signed(a - b, (v) => kwh(v, 0)),
  cost: (a, b) => signed(a - b, money),
  cost_per_100km: (a, b) => signed(a - b, money),
  temp_c: (a, b) => signed(a - b, (v) => `${v.toFixed(1)} °C`),
}

function signed(change: number, format: (v: number) => string): string {
  const size = Math.round(Math.abs(change) * 100) / 100
  return `${!size ? '±' : change > 0 ? '+' : '−'}${format(size)}`
}

const METRICS: { key: string; label: string; title: string; value: (m: Month) => number | null; show: (m: Month) => string }[] = [
  { key: 'distance', label: 'Distance', title: 'Distance', value: (m) => distValue(m.distance_km), show: (m) => dist(m.distance_km) },
  { key: 'charged', label: 'Charged', title: 'Energy charged', value: (m) => m.charged_kwh, show: (m) => kwh(m.charged_kwh) },
  { key: 'efficiency', label: 'Consumption', title: 'Consumption', value: (m) => (m.efficiency ? efficiencyValue(m.efficiency) : null), show: (m) => efficiency(m.efficiency) },
  { key: 'cost', label: 'Cost', title: 'Charging cost', value: (m) => m.cost, show: (m) => money(m.cost) },
  { key: 'per100', label: 'Cost per 100 km', title: 'Cost per 100 km', value: (m) => m.cost_per_100km, show: (m) => money(m.cost_per_100km) },
]

export function Monthly() {
  const { data: months } = useLive<Month[]>('/months')
  const [picked, setPicked] = useState<string | null>(null)
  if (!months) return null

  if (!months.length) {
    return (
      <>
        <div className="page-head">
          <h1>Stats</h1>
          <StatsMode />
        </div>
        <div className="card"><Empty>Nothing logged yet.</Empty></div>
      </>
    )
  }

  const found = months.findIndex((m) => m.month === picked)
  const i = found < 0 ? months.length - 1 : found
  const m = months[i]
  const empty = !m.trips && !m.charges

  return (
    <>
      <div className="page-head">
        <h1>Stats</h1>
        <div className="row">
          <StatsMode />
          <div className="row nowrap" style={{ gap: 6 }}>
            <button className="btn" aria-label="Previous month" disabled={i === 0} onClick={() => setPicked(months[i - 1].month)}>‹</button>
            <select aria-label="Month" style={{ width: 'auto' }} value={m.month} onChange={(e) => setPicked(e.target.value)}>
              {[...months].reverse().map((o) => (
                <option key={o.month} value={o.month}>{monthName(o.month)}{o.to_date ? ' (to date)' : ''}</option>
              ))}
            </select>
            <button className="btn" aria-label="Next month" disabled={i === months.length - 1} onClick={() => setPicked(months[i + 1].month)}>›</button>
          </div>
        </div>
      </div>

      <MonthTiles m={m} />
      <p className="hint">
        {empty && `Nothing logged in ${monthName(m.month)}${m.to_date ? ' yet' : ''}. `}
        {m.to_date && 'Month to date: changes compare it with the same days of the earlier month. '}
        {m.logged_from != null && `Logging started ${day(m.logged_from)}, so this is not a whole month. `}
      </p>

      <MonthChart months={months} selected={m.month} onSelect={setPicked} />
      <MonthTable months={months} selected={m.month} onSelect={setPicked} />
    </>
  )
}

function MonthTiles({ m }: { m: Month }) {
  const [year, mm] = m.month.split('-').map(Number)
  const previous = new Date(Date.UTC(year, mm - 2, 1)).toISOString().slice(0, 7)
  const lastYear = `${year - 1}${m.month.slice(4)}`
  const empty = !m.trips && !m.charges

  const changes = (key: Key) => {
    if (empty) return null
    return ([[previous, m.vs_previous], [lastYear, m.vs_last_year]] as const).map(([month, vs]) => {
      // The year only where it differs, to keep the line short.
      const name = monthName(month, 'short', !month.startsWith(`${year}-`))
      const change = vs?.[key]
      const value = m[key]
      return (
        <div key={month}>
          {!vs
            ? `No data for ${name}`
            : change == null || value == null
              ? `${dash} vs ${name}`
              : `${CHANGE[key](value, value - change)} vs ${name}`}
        </div>
      )
    })
  }

  const d = split(dist(m.distance_km, 0))
  const time = split(duration(m.drive_seconds))
  const odo = split(dist(m.odo_end, 0))
  const eff = split(efficiency(m.efficiency))
  const used = split(kwh(m.used_kwh, 0))
  const charged = split(kwh(m.charged_kwh, 0))

  return (
    <div className="grid tiles">
      <Tile icon="route" label="Distance" value={d.value} unit={d.unit} sub={changes('distance_km')} />
      <Tile icon="car" label="Trips" value={m.trips} sub={changes('trips')} />
      <Tile icon="clock" label="Driving time" value={time.value} unit={time.unit} sub={changes('drive_seconds')} />
      <Tile icon="leaf" label="Consumption" value={eff.value} unit={eff.unit} sub={changes('efficiency')} />
      <Tile icon="battery" label="Energy used" value={used.value} unit={used.unit} sub={changes('used_kwh')} />
      <Tile
        icon="bolt" label="Energy charged" value={charged.value} unit={charged.unit}
        sub={<><div>AC {kwh(m.ac_kwh, 0)}, DC {kwh(m.dc_kwh, 0)}</div>{changes('charged_kwh')}</>}
      />
      <Tile icon="plug" label="Charging sessions" value={m.charges} sub={changes('charges')} />
      <Tile
        icon="chart" label="Charging cost" value={money(m.cost)}
        sub={<>{!!m.unpriced_charges && <div>{m.unpriced_charges} sessions have no price yet</div>}{changes('cost')}</>}
      />
      <Tile icon="gauge" label="Cost per 100 km" value={money(m.cost_per_100km)} sub={changes('cost_per_100km')} />
      <Tile icon="sun" label="Outside temperature" value={temp(m.temp_c)} sub={<><div>Average on trips</div>{changes('temp_c')}</>} />
      <Tile
        icon="activity" label="Odometer" value={odo.value} unit={odo.unit}
        sub={m.odo_start != null ? `${dist(m.odo_start, 0)} at the start` : undefined}
      />
    </div>
  )
}

function MonthChart({ months, selected, onSelect }: { months: Month[]; selected: string; onSelect: (month: string) => void }) {
  const [key, setKey] = useState('distance')
  const metric = METRICS.find((x) => x.key === key)!
  const stacked = key === 'charged'
  const series = months.map((m) => ({ ...m, label: bucketLabel(`${m.month}-01`, 'month'), value: metric.value(m) }))
  const cells = series.map((r) => <Cell key={r.month} fillOpacity={r.month === selected ? 1 : 0.45} />)
  const bar = {
    maxBarSize: 24,
    isAnimationActive: false,
    cursor: 'pointer',
    onClick: (d: any) => onSelect(d.payload.month),
  }

  return (
    <div className="card">
      <div className="card-head">
        <h2>{metric.title} per month</h2>
        <div className="seg wrap" role="group" aria-label="Chart shows">
          {METRICS.map((x) => (
            <button key={x.key} className={x.key === key ? 'on' : ''} aria-pressed={x.key === key} onClick={() => setKey(x.key)}>{x.label}</button>
          ))}
        </div>
      </div>
      {stacked && (
        <div className="legend">
          <span><i style={{ background: 'var(--series-1)' }} />AC</span>
          <span><i style={{ background: 'var(--series-2)' }} />DC fast charging</span>
        </div>
      )}
      <Bars data={series}>
        <YAxis {...axis} axisLine={false} width={44} />
        <Tooltip
          cursor={{ fill: 'var(--wash)' }}
          content={<Tip
            title={(r) => `${monthName(r.month)}${r.to_date ? ', month to date' : ''}`}
            rows={(r) => stacked
              ? [
                { label: 'AC', value: kwh(r.ac_kwh), color: 'var(--series-1)' },
                { label: 'DC', value: kwh(r.dc_kwh), color: 'var(--series-2)' },
              ]
              : [{ label: metric.title, value: metric.show(r), color: 'var(--series-1)' }]}
          />}
        />
        {stacked ? (
          <>
            <Bar dataKey="ac_kwh" stackId="e" fill="var(--series-1)" stroke="var(--surface)" strokeWidth={2} {...bar}>{cells}</Bar>
            <Bar dataKey="dc_kwh" stackId="e" fill="var(--series-2)" stroke="var(--surface)" strokeWidth={2} radius={[4, 4, 0, 0]} {...bar}>{cells}</Bar>
          </>
        ) : (
          <Bar dataKey="value" fill="var(--series-1)" radius={[4, 4, 0, 0]} {...bar}>{cells}</Bar>
        )}
      </Bars>
      <p className="hint" style={{ marginTop: 8 }}>
        {key === 'efficiency' && `In ${efficiencyUnit()}. `}
        The last bar is the month to date.
      </p>
    </div>
  )
}

function MonthTable({ months, selected, onSelect }: { months: Month[]; selected: string; onSelect: (month: string) => void }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2>All months</h2>
        <a className="btn" href="/api/export/months.csv">Export CSV</a>
      </div>
      <div className="scroll">
        <table className="plain months nums">
          <thead>
            <tr>
              <th>Month</th>
              {['Trips', 'Distance', 'Driving', 'Used', 'Consumption', 'AC', 'DC', 'Sessions', 'Cost', 'Per 100 km', 'Odometer', 'Temp.'].map((h) => (
                <th key={h} className="right">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {[...months].reverse().map((m) => (
              <tr key={m.month} className={m.month === selected ? 'on' : ''}>
                <td>
                  <button className="btn plain" aria-pressed={m.month === selected} onClick={() => onSelect(m.month)}>
                    {monthName(m.month, 'short')}
                  </button>
                  {m.to_date && <span className="pill">to date</span>}
                </td>
                {[
                  m.trips, dist(m.distance_km, 0), duration(m.drive_seconds), kwh(m.used_kwh, 0), efficiency(m.efficiency),
                  kwh(m.ac_kwh, 0), kwh(m.dc_kwh, 0), m.charges, money(m.cost), money(m.cost_per_100km), dist(m.odo_end, 0), temp(m.temp_c),
                ].map((v, i) => <td key={i} className="right">{v}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
