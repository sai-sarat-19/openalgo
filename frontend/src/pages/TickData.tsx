import {
  Activity,
  Archive,
  BarChart3,
  Circle,
  Database,
  Download,
  FileText,
  Loader2,
  Pause,
  Play,
  Plus,
  Search,
  Settings,
  Trash2,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  createChart,
  type IChartApi,
} from 'lightweight-charts'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { showToast } from '@/utils/toast'

// ─── Types ────────────────────────────────────────────────────────────────────

interface TickConfig {
  id: number
  symbol: string
  exchange: string
  instrument_type: string
  expiry: string | null
  strike: number | null
  mode: number
  enabled: boolean
  added_at: string
}

interface TickSettings {
  retention_days: number
  auto_start: boolean
  recording_active: boolean
  flush_interval_sec: number
}

interface TickStatus {
  recording: boolean
  auto_start: boolean
  market_open: boolean
  subscribed_count: number
  subscribed_symbols: string[]
  tick_count: number
  retention_days: number
  tick_buffer_size: number
  depth_buffer_size: number
}

interface ChartInstrumentRow {
  exchange: string
  symbol: string
  tick_count: number
}

interface ChartSelectOption {
  value: string
  label: string
  hasData: boolean
}

interface SearchResult {
  symbol: string
  exchange: string
  name: string
  expiry: string | null
  strike: number | null
  instrumenttype: string
  tick_size: number | null
}

/** `/tickdata/api/data` tick rows */
interface TickChartRow {
  timestamp: number
  ltp?: number | null
  close?: number | null
}

/** `/tickdata/api/data/candles` rows (`time` = Unix seconds) */
interface CandleChartRow {
  time: number
  open: number
  high: number
  low: number
  close: number
  volume?: number | null
}

// ─── Helpers ──────────────────────────────────────────────────────────────────

const MODE_LABELS: Record<number, string> = { 1: 'LTP', 2: 'Quote', 3: 'Depth' }

function formatLocalYmd(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function localYmdToStartMs(ymd: string): number {
  const [y, m, d] = ymd.split('-').map(Number)
  if (!y || !m || !d) return Number.NaN
  return new Date(y, m - 1, d, 0, 0, 0, 0).getTime()
}

function localYmdToEndMs(ymd: string): number {
  const [y, m, d] = ymd.split('-').map(Number)
  if (!y || !m || !d) return Number.NaN
  return new Date(y, m - 1, d, 23, 59, 59, 999).getTime()
}

function parseExchangeSymbol(key: string): { exchange: string; symbol: string } | null {
  const i = key.indexOf(':')
  if (i <= 0) return null
  return { exchange: key.slice(0, i), symbol: key.slice(i + 1) }
}

async function fetchCSRF(): Promise<string> {
  const r = await fetch('/auth/csrf-token', { credentials: 'include' })
  const d = await r.json()
  return d.csrf_token
}

async function api(path: string, opts?: RequestInit) {
  const res = await fetch(`/tickdata/api${path}`, { credentials: 'include', ...opts })
  return res.json()
}

async function apiPost(path: string, body: unknown) {
  const csrf = await fetchCSRF()
  return api(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
    body: JSON.stringify(body),
  })
}

async function apiPut(path: string, body: unknown) {
  const csrf = await fetchCSRF()
  return api(path, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
    body: JSON.stringify(body),
  })
}

async function apiDelete(path: string) {
  const csrf = await fetchCSRF()
  return api(path, { method: 'DELETE', headers: { 'X-CSRFToken': csrf } })
}

// ─── Component ────────────────────────────────────────────────────────────────

export default function TickData() {
  const [configs, setConfigs] = useState<TickConfig[]>([])
  const [settings, setSettings] = useState<TickSettings | null>(null)
  const [status, setStatus] = useState<TickStatus | null>(null)
  const [loading, setLoading] = useState(true)

  // Add instrument dialog
  const [showAddDialog, setShowAddDialog] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [searchExchange, setSearchExchange] = useState('')
  const [searchResults, setSearchResults] = useState<SearchResult[]>([])
  const [searching, setSearching] = useState(false)
  const [selectedMode, setSelectedMode] = useState<number>(2)

  // Settings dialog
  const [showSettings, setShowSettings] = useState(false)
  const [retentionInput, setRetentionInput] = useState(15)

  // Chart
  const chartContainerRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const chartResizeHandlerRef = useRef<(() => void) | null>(null)
  const [chartSymbol, setChartSymbol] = useState('')
  const [chartTimeframe, setChartTimeframe] = useState('tick')
  const [chartLoading, setChartLoading] = useState(false)
  const [chartInstruments, setChartInstruments] = useState<ChartInstrumentRow[]>([])

  const [exportFromDate, setExportFromDate] = useState(() => {
    const t = new Date()
    t.setDate(t.getDate() - 7)
    return formatLocalYmd(t)
  })
  const [exportToDate, setExportToDate] = useState(() => formatLocalYmd(new Date()))
  const [exportSelected, setExportSelected] = useState<string[]>([])
  const [exportBusy, setExportBusy] = useState(false)

  const TIMEFRAMES = [
    { value: 'tick', label: 'Tick' },
    { value: '1', label: '1m' },
    { value: '3', label: '3m' },
    { value: '5', label: '5m' },
    { value: '15', label: '15m' },
    { value: '30', label: '30m' },
    { value: '60', label: '1H' },
  ]

  // Quick Add Chain dialog
  const [showChainDialog, setShowChainDialog] = useState(false)
  const [chainUnderlying, setChainUnderlying] = useState('')
  const [chainExchange, setChainExchange] = useState('NFO')
  const [chainExpiry, setChainExpiry] = useState('')
  const [chainType, setChainType] = useState('CEPE')
  const [chainStrikeMode, setChainStrikeMode] = useState<'all' | 'range'>('range')
  const [chainATMRange, setChainATMRange] = useState(5)
  const [chainMode, setChainMode] = useState(2)
  const [chainAdding, setChainAdding] = useState(false)
  const [availableExpiries, setAvailableExpiries] = useState<string[]>([])

  // ── Data fetching ──

  const loadConfigs = useCallback(async () => {
    const data = await api('/config')
    if (data.status === 'success') setConfigs(data.data)
  }, [])

  const loadSettings = useCallback(async () => {
    const data = await api('/settings')
    if (data.status === 'success') {
      setSettings(data.data)
      setRetentionInput(data.data.retention_days)
    }
  }, [])

  const loadStatus = useCallback(async () => {
    const data = await api('/status')
    if (data.status === 'success') setStatus(data.data)
  }, [])

  const loadChartInstruments = useCallback(async () => {
    const data = await api('/data/instruments')
    if (data.status === 'success' && Array.isArray(data.data)) {
      setChartInstruments(data.data as ChartInstrumentRow[])
    }
  }, [])

  const loadAll = useCallback(async () => {
    setLoading(true)
    await Promise.all([loadConfigs(), loadSettings(), loadStatus(), loadChartInstruments()])
    setLoading(false)
  }, [loadConfigs, loadSettings, loadStatus, loadChartInstruments])

  useEffect(() => {
    loadAll()
    const interval = setInterval(() => {
      void loadStatus()
      void loadChartInstruments()
    }, 5000)
    return () => clearInterval(interval)
  }, [loadAll, loadStatus, loadChartInstruments])

  const chartOptions = useMemo((): ChartSelectOption[] => {
    const byKey = new Map<string, ChartSelectOption>()
    for (const c of chartInstruments) {
      const k = `${c.exchange}:${c.symbol}`
      byKey.set(k, {
        value: k,
        label: `${k} (${Number(c.tick_count).toLocaleString()} ticks)`,
        hasData: true,
      })
    }
    for (const cfg of configs) {
      const k = `${cfg.exchange}:${cfg.symbol}`
      if (!byKey.has(k)) {
        byKey.set(k, {
          value: k,
          label: `${k} (no ticks yet)`,
          hasData: false,
        })
      }
    }
    return Array.from(byKey.values()).sort((a, b) => a.value.localeCompare(b.value))
  }, [chartInstruments, configs])

  const exportableOptions = useMemo(
    () => chartOptions.filter((o) => o.hasData),
    [chartOptions],
  )

  useEffect(() => {
    const valid = new Set(exportableOptions.map((o) => o.value))
    setExportSelected((prev) => {
      const kept = prev.filter((x) => valid.has(x))
      if (kept.length > 0) return kept
      if (exportableOptions.length > 0) return exportableOptions.map((o) => o.value)
      return []
    })
  }, [exportableOptions])

  // ── Actions ──

  const handleStart = async () => {
    await apiPost('/start', {})
    showToast.success('Recording started')
    loadStatus()
  }

  const handleStop = async () => {
    await apiPost('/stop', {})
    showToast.success('Recording stopped')
    loadStatus()
  }

  const handleToggleAutoStart = async () => {
    if (!settings) return
    await apiPut('/settings', { auto_start: !settings.auto_start })
    loadSettings()
  }

  const handleSaveSettings = async () => {
    await apiPut('/settings', { retention_days: retentionInput })
    showToast.success('Settings saved')
    setShowSettings(false)
    loadSettings()
  }

  const handleSearch = async () => {
    if (searchQuery.length < 2) return
    setSearching(true)
    try {
      const params = new URLSearchParams()
      params.append('q', searchQuery)
      if (searchExchange && searchExchange !== 'all') params.append('exchange', searchExchange)

      const response = await fetch(`/search/api/search?${params.toString()}`, {
        credentials: 'include',
      })

      if (response.ok) {
        const data = await response.json()
        const results = data.results || []
        setSearchResults(
          results.slice(0, 30).map((r: Record<string, unknown>) => ({
            symbol: (r.symbol as string) || '',
            exchange: (r.exchange as string) || '',
            name: (r.name as string) || '',
            expiry: (r.expiry as string) || null,
            strike: (r.strike as number) || null,
            instrumenttype: (r.instrumenttype as string) || 'EQ',
            tick_size: (r.tick_size as number) || null,
          }))
        )
      } else {
        setSearchResults([])
      }
    } catch {
      setSearchResults([])
    }
    setSearching(false)
  }

  const handleAddInstrument = async (result: SearchResult) => {
    const instrType =
      result.instrumenttype === 'FUT'
        ? 'FUT'
        : result.symbol.endsWith('CE')
          ? 'CE'
          : result.symbol.endsWith('PE')
            ? 'PE'
            : 'EQ'

    const data = await apiPost('/config', {
      symbol: result.symbol,
      exchange: result.exchange,
      instrument_type: instrType,
      expiry: result.expiry || null,
      strike: result.strike || null,
      mode: selectedMode,
    })
    if (data.status === 'success') {
      showToast.success(`Added ${result.symbol}`)
      loadConfigs()
      loadChartInstruments()
    } else {
      showToast.error(data.message || 'Failed to add')
    }
  }

  const handleDeleteConfig = async (id: number) => {
    const data = await apiDelete(`/config/${id}`)
    if (data.status === 'success') {
      showToast.success('Removed')
      loadConfigs()
    }
  }

  const handleToggleEnabled = async (config: TickConfig) => {
    await apiPut(`/config/${config.id}`, { enabled: !config.enabled })
    loadConfigs()
  }

  const loadChart = useCallback(async (sym: string, tf: string) => {
    if (!sym) return
    const parts = sym.split(':')
    if (parts.length !== 2) return
    const [exchange, symbol] = parts
    const encSym = encodeURIComponent(symbol)
    const encEx = encodeURIComponent(exchange)

    if (chartResizeHandlerRef.current) {
      window.removeEventListener('resize', chartResizeHandlerRef.current)
      chartResizeHandlerRef.current = null
    }

    setChartLoading(true)
    try {
      // order=desc → newest `limit` ticks, chronologically returned (matches chart / inject samples)
      let url = `/data?symbol=${encSym}&exchange=${encEx}&limit=50000&order=desc`
      if (tf !== 'tick') {
        url = `/data/candles?symbol=${encSym}&exchange=${encEx}&interval=${encodeURIComponent(tf)}`
      }
      const data = await api(url)
      if (data.status !== 'success' || !Array.isArray(data.data) || data.data.length === 0) {
        if (data.status === 'error' && typeof data.message === 'string') {
          console.warn('Tick chart API:', data.message)
        }
        // Destroy old chart if no data
        if (chartRef.current) {
          chartRef.current.remove()
          chartRef.current = null
        }
        setChartLoading(false)
        return
      }

      // Destroy old chart
      if (chartRef.current) {
        chartRef.current.remove()
        chartRef.current = null
      }

      const container = chartContainerRef.current
      if (!container) {
        setChartLoading(false)
        return
      }

      const w = Math.max(200, container.clientWidth || container.offsetWidth)
      const h = 350

      const isDarkMode = document.documentElement.classList.contains('dark')

      const chart = createChart(container, {
        width: w,
        height: h,
        layout: {
          background: { type: ColorType.Solid, color: 'transparent' },
          textColor: isDarkMode ? '#a6adbb' : '#333',
        },
        grid: {
          vertLines: { color: isDarkMode ? 'rgba(166,173,187,0.1)' : 'rgba(0,0,0,0.1)' },
          horzLines: { color: isDarkMode ? 'rgba(166,173,187,0.1)' : 'rgba(0,0,0,0.1)' },
        },
        rightPriceScale: {
          borderColor: isDarkMode ? 'rgba(166,173,187,0.2)' : 'rgba(0,0,0,0.2)',
          scaleMargins: { top: 0.1, bottom: tf === 'tick' ? 0.05 : 0.25 },
        },
        timeScale: {
          borderColor: isDarkMode ? 'rgba(166,173,187,0.2)' : 'rgba(0,0,0,0.2)',
          timeVisible: true,
          secondsVisible: tf === 'tick',
        },
        crosshair: { mode: CrosshairMode.Normal },
      })

      if (tf === 'tick') {
        // Line chart for raw ticks
        const series = chart.addSeries(LineSeries, {
          color: '#3b82f6',
          lineWidth: 2,
          priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
        })
        // Lightweight Charts: one point per `time` (second). Collapse duplicates; use ltp else close.
        const bySecond = new Map<number, number>()
        for (const row of data.data as TickChartRow[]) {
          const tsRaw = row.timestamp
          const ts = typeof tsRaw === 'number' ? tsRaw : Number(tsRaw)
          if (!Number.isFinite(ts)) continue
          const sec = Math.floor(ts / 1000)
          const raw = row.ltp ?? row.close
          const v = typeof raw === 'number' ? raw : Number(raw)
          if (!Number.isFinite(v)) continue
          bySecond.set(sec, v)
        }
        const lineData = Array.from(bySecond.entries())
          .sort((a, b) => a[0] - b[0])
          .map(([time, value]) => ({
            time: time as Parameters<typeof series.setData>[0][0]['time'],
            value,
          }))
        if (lineData.length === 0) {
          chart.remove()
          setChartLoading(false)
          return
        }
        series.setData(lineData)
      } else {
        // Candlestick + volume for aggregated candles (same as HistorifyCharts.tsx)
        const candleSeries = chart.addSeries(CandlestickSeries, {
          upColor: '#22c55e',
          downColor: '#ef4444',
          borderVisible: false,
          wickUpColor: '#22c55e',
          wickDownColor: '#ef4444',
        })

        const volumeSeries = chart.addSeries(HistogramSeries, {
          color: '#26a69a',
          priceFormat: { type: 'volume' },
          priceScaleId: '',
        })
        volumeSeries.priceScale().applyOptions({
          scaleMargins: { top: 0.8, bottom: 0 },
        })

        const rows = data.data as CandleChartRow[]
        const candleData = rows.map((d) => ({
          time: Number(d.time) as Parameters<typeof candleSeries.setData>[0][0]['time'],
          open: Number(d.open),
          high: Number(d.high),
          low: Number(d.low),
          close: Number(d.close),
        }))
        candleSeries.setData(candleData)

        const volumeData = rows.map((d, i) => ({
          time: Number(d.time) as Parameters<typeof volumeSeries.setData>[0][0]['time'],
          value: Number(d.volume) || 0,
          color: candleData[i].close >= candleData[i].open
            ? 'rgba(34,197,94,0.4)'
            : 'rgba(239,68,68,0.4)',
        }))
        volumeSeries.setData(volumeData)
      }

      chart.timeScale().fitContent()
      chartRef.current = chart

      const handleResize = () => {
        if (chartRef.current && chartContainerRef.current) {
          const el = chartContainerRef.current
          chartRef.current.applyOptions({ width: Math.max(200, el.clientWidth || el.offsetWidth) })
        }
      }
      chartResizeHandlerRef.current = handleResize
      window.addEventListener('resize', handleResize)

    } catch (err) {
      console.error('Chart error:', err)
    }
    setChartLoading(false)
  }, [])

  // Keep chart instrument valid: prefer symbols that already have stored ticks
  useEffect(() => {
    const keys = new Set(chartOptions.map((o) => o.value))
    if (chartSymbol && keys.has(chartSymbol)) return
    if (chartOptions.length === 0) {
      if (chartSymbol) setChartSymbol('')
      return
    }
    const withData = chartOptions.find((o) => o.hasData)
    setChartSymbol((withData ?? chartOptions[0]).value)
  }, [chartOptions, chartSymbol])

  // Load chart when symbol or timeframe changes
  useEffect(() => {
    if (chartSymbol) loadChart(chartSymbol, chartTimeframe)
  }, [chartSymbol, chartTimeframe, loadChart])

  // Cleanup chart on unmount
  useEffect(() => {
    return () => {
      if (chartResizeHandlerRef.current) {
        window.removeEventListener('resize', chartResizeHandlerRef.current)
        chartResizeHandlerRef.current = null
      }
      if (chartRef.current) {
        chartRef.current.remove()
        chartRef.current = null
      }
    }
  }, [])

  const handleLoadExpiries = async (underlying: string) => {
    if (!underlying) return
    try {
      const res = await fetch(
        `/search/api/expiries?exchange=${chainExchange}&underlying=${underlying.toUpperCase()}`,
        { credentials: 'include' }
      )
      const data = await res.json()
      if (data.status === 'success' && Array.isArray(data.expiries) && data.expiries.length > 0) {
        setAvailableExpiries(data.expiries)
        setChainExpiry(data.expiries[0])
      } else {
        setAvailableExpiries([])
      }
    } catch {
      setAvailableExpiries([])
    }
  }

  const handleAddChain = async () => {
    if (!chainUnderlying) {
      showToast.error('Enter underlying symbol')
      return
    }
    setChainAdding(true)
    try {
      const body: Record<string, unknown> = {
        underlying: chainUnderlying.toUpperCase(),
        exchange: chainExchange,
        instrument_type: chainType,
        mode: chainMode,
      }
      if (chainType !== 'FUT' && chainExpiry) {
        body.expiry = chainExpiry
      }
      if (chainType !== 'FUT' && chainStrikeMode === 'range') {
        body.atm_range = chainATMRange
      }
      const data = await apiPost('/config/chain', body)
      if (data.status === 'success') {
        showToast.success(`Added ${data.added} instruments`)
        setShowChainDialog(false)
        loadConfigs()
        loadChartInstruments()
      } else {
        showToast.error(data.message || 'Failed to add chain')
      }
    } catch (err) {
      showToast.error('Error adding chain')
    }
    setChainAdding(false)
  }

  const toggleExportKey = (key: string, checked: boolean) => {
    setExportSelected((prev) => {
      if (checked) return prev.includes(key) ? prev : [...prev, key]
      return prev.filter((x) => x !== key)
    })
  }

  const handleSelectAllExport = () => {
    setExportSelected(exportableOptions.map((o) => o.value))
  }

  const handleClearExportSelection = () => {
    setExportSelected([])
  }

  const handleDownloadExport = async (packaging: 'combined' | 'zip') => {
    if (exportSelected.length === 0) {
      showToast.error('Select at least one symbol with stored ticks')
      return
    }
    const fromMs = localYmdToStartMs(exportFromDate)
    const toMs = localYmdToEndMs(exportToDate)
    if (!Number.isFinite(fromMs) || !Number.isFinite(toMs)) {
      showToast.error('Invalid date range')
      return
    }
    if (fromMs > toMs) {
      showToast.error('From date must be on or before To date')
      return
    }
    const instruments: { exchange: string; symbol: string }[] = []
    for (const key of exportSelected) {
      const p = parseExchangeSymbol(key)
      if (p) instruments.push(p)
    }
    if (instruments.length === 0) {
      showToast.error('Invalid symbol selection')
      return
    }
    const isZip = packaging === 'zip'
    const payload: Record<string, unknown> = {
      instruments,
      from_ms: fromMs,
      to_ms: toMs,
    }
    if (isZip) {
      payload.packaging = 'zip'
    }
    setExportBusy(true)
    try {
      const csrf = await fetchCSRF()
      const res = await fetch('/tickdata/api/data/export', {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': csrf,
        },
        body: JSON.stringify(payload),
      })
      const ct = res.headers.get('Content-Type') || ''
      if (!res.ok) {
        let msg = res.statusText
        if (ct.includes('application/json')) {
          const j = (await res.json()) as { message?: string }
          if (j.message) msg = j.message
        }
        showToast.error(msg)
        return
      }
      if (isZip) {
        if (!ct.includes('zip') && !ct.includes('octet-stream')) {
          showToast.error('Unexpected response (expected ZIP)')
          return
        }
      } else if (!ct.includes('csv')) {
        showToast.error('Unexpected response (expected CSV)')
        return
      }
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = isZip
        ? `ticks_export_${exportFromDate}_to_${exportToDate}_per_symbol.zip`
        : `ticks_export_${exportFromDate}_to_${exportToDate}.csv`
      a.rel = 'noopener'
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
      showToast.success(isZip ? 'ZIP downloaded (one CSV per symbol inside)' : 'CSV downloaded')
    } catch {
      showToast.error('Download failed')
    } finally {
      setExportBusy(false)
    }
  }

  /** One CSV file for the instrument currently chosen in the Tick Chart dropdown (GET export). */
  const handleDownloadSingleCsv = async () => {
    if (!chartSymbol) {
      showToast.error('Choose an instrument in the Tick Chart dropdown above')
      return
    }
    const parsed = parseExchangeSymbol(chartSymbol)
    if (!parsed) {
      showToast.error('Invalid chart instrument')
      return
    }
    const chartOpt = chartOptions.find((o) => o.value === chartSymbol)
    if (!chartOpt?.hasData) {
      showToast.error('No stored ticks for this chart symbol — pick one that shows a tick count')
      return
    }
    const fromMs = localYmdToStartMs(exportFromDate)
    const toMs = localYmdToEndMs(exportToDate)
    if (!Number.isFinite(fromMs) || !Number.isFinite(toMs)) {
      showToast.error('Invalid date range')
      return
    }
    if (fromMs > toMs) {
      showToast.error('From date must be on or before To date')
      return
    }
    setExportBusy(true)
    try {
      const q = new URLSearchParams({
        symbol: parsed.symbol,
        exchange: parsed.exchange,
        from: String(fromMs),
        to: String(toMs),
      })
      const res = await fetch(`/tickdata/api/data/export?${q.toString()}`, {
        method: 'GET',
        credentials: 'include',
      })
      const ct = res.headers.get('Content-Type') || ''
      if (!res.ok) {
        let msg = res.statusText
        if (ct.includes('application/json')) {
          const j = (await res.json()) as { message?: string }
          if (j.message) msg = j.message
        }
        showToast.error(msg)
        return
      }
      if (!ct.includes('csv')) {
        showToast.error('Unexpected response (expected CSV)')
        return
      }
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `ticks_${parsed.exchange}_${parsed.symbol}_${exportFromDate}_to_${exportToDate}.csv`
      a.rel = 'noopener'
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
      showToast.success('Single-symbol CSV downloaded')
    } catch {
      showToast.error('Download failed')
    } finally {
      setExportBusy(false)
    }
  }

  const selectedChartOption = chartOptions.find((o) => o.value === chartSymbol)

  // ── Render ──

  if (loading) {
    return (
      <div className="flex items-center justify-center min-h-[400px]">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    )
  }

  return (
    <div className="py-6 space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold">Tick Data</h1>
          <p className="text-muted-foreground mt-1">
            Record and store live tick data for selected instruments
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => setShowSettings(true)}>
            <Settings className="h-4 w-4 mr-1" />
            Settings
          </Button>
          <Button variant="outline" size="sm" onClick={() => setShowChainDialog(true)}>
            <Database className="h-4 w-4 mr-1" />
            Add Chain
          </Button>
          <Button variant="outline" size="sm" onClick={() => setShowAddDialog(true)}>
            <Plus className="h-4 w-4 mr-1" />
            Add Instrument
          </Button>
        </div>
      </div>

      {/* Status Bar */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
        <Card>
          <CardContent className="pt-4 pb-3">
            <div className="flex items-center gap-2">
              <Circle
                className={`h-3 w-3 ${status?.recording ? 'fill-green-500 text-green-500' : 'fill-gray-400 text-gray-400'}`}
              />
              <span className="text-sm font-medium">
                {status?.recording ? 'Recording' : 'Stopped'}
              </span>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-4 pb-3">
            <div className="flex items-center gap-2">
              <Activity
                className={`h-4 w-4 ${status?.market_open ? 'text-green-500' : 'text-red-500'}`}
              />
              <span className="text-sm">{status?.market_open ? 'Market Open' : 'Market Closed'}</span>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-4 pb-3">
            <div className="text-sm">
              <span className="text-muted-foreground">Instruments: </span>
              <span className="font-medium">{status?.subscribed_count ?? 0}</span>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-4 pb-3">
            <div className="text-sm">
              <span className="text-muted-foreground">Ticks: </span>
              <span className="font-medium">{status?.tick_count?.toLocaleString() ?? 0}</span>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-4 pb-3">
            <div className="text-sm">
              <span className="text-muted-foreground">Retention: </span>
              <span className="font-medium">{settings?.retention_days ?? 15}d</span>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Controls */}
      <div className="flex items-center gap-4">
        {status?.recording ? (
          <Button variant="destructive" size="sm" onClick={handleStop}>
            <Pause className="h-4 w-4 mr-1" />
            Stop Recording
          </Button>
        ) : (
          <Button size="sm" onClick={handleStart}>
            <Play className="h-4 w-4 mr-1" />
            Start Recording
          </Button>
        )}
        <div className="flex items-center gap-2">
          <Switch checked={settings?.auto_start ?? true} onCheckedChange={handleToggleAutoStart} />
          <Label className="text-sm">Auto-start with market</Label>
        </div>
      </div>

      {/* Instruments Table */}
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-lg flex items-center gap-2">
            <Database className="h-5 w-5" />
            Configured Instruments ({configs.length})
          </CardTitle>
        </CardHeader>
        <CardContent>
          {configs.length === 0 ? (
            <div className="text-center py-8 text-muted-foreground">
              <p>No instruments configured.</p>
              <Button
                variant="outline"
                size="sm"
                className="mt-2"
                onClick={() => setShowAddDialog(true)}
              >
                <Plus className="h-4 w-4 mr-1" />
                Add your first instrument
              </Button>
            </div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Enabled</TableHead>
                  <TableHead>Symbol</TableHead>
                  <TableHead>Exchange</TableHead>
                  <TableHead>Type</TableHead>
                  <TableHead>Expiry</TableHead>
                  <TableHead>Strike</TableHead>
                  <TableHead>Mode</TableHead>
                  <TableHead className="w-[60px]" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {configs.map((cfg) => (
                  <TableRow key={cfg.id}>
                    <TableCell>
                      <Switch
                        checked={cfg.enabled}
                        onCheckedChange={() => handleToggleEnabled(cfg)}
                      />
                    </TableCell>
                    <TableCell className="font-medium">{cfg.symbol}</TableCell>
                    <TableCell>{cfg.exchange}</TableCell>
                    <TableCell>
                      <Badge variant="outline">{cfg.instrument_type}</Badge>
                    </TableCell>
                    <TableCell>{cfg.expiry ?? '—'}</TableCell>
                    <TableCell>{cfg.strike ?? '—'}</TableCell>
                    <TableCell>
                      <Badge
                        variant={cfg.mode === 3 ? 'default' : cfg.mode === 2 ? 'secondary' : 'outline'}
                      >
                        {MODE_LABELS[cfg.mode] ?? cfg.mode}
                      </Badge>
                    </TableCell>
                    <TableCell>
                      <Button
                        variant="ghost"
                        size="icon"
                        onClick={() => handleDeleteConfig(cfg.id)}
                      >
                        <Trash2 className="h-4 w-4 text-destructive" />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {/* ── Add Instrument Dialog ── */}
      <Dialog open={showAddDialog} onOpenChange={setShowAddDialog}>
        <DialogContent className="sm:max-w-[500px]">
          <DialogHeader>
            <DialogTitle>Add Instrument</DialogTitle>
            <DialogDescription>
              Search for a symbol and add it to tick recording.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="flex gap-2">
              <Input
                placeholder="Search symbol (e.g. NIFTY, RELIANCE)"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleSearch()}
                className="flex-1"
              />
              <Select value={searchExchange} onValueChange={setSearchExchange}>
                <SelectTrigger className="w-[100px]">
                  <SelectValue placeholder="All" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All</SelectItem>
                  <SelectItem value="NSE">NSE</SelectItem>
                  <SelectItem value="BSE">BSE</SelectItem>
                  <SelectItem value="NFO">NFO</SelectItem>
                  <SelectItem value="BFO">BFO</SelectItem>
                  <SelectItem value="MCX">MCX</SelectItem>
                  <SelectItem value="CDS">CDS</SelectItem>
                </SelectContent>
              </Select>
              <Button onClick={handleSearch} disabled={searching}>
                {searching ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
              </Button>
            </div>
            <div className="flex items-center gap-2">
              <Label>Mode:</Label>
              <Select
                value={String(selectedMode)}
                onValueChange={(v) => setSelectedMode(Number(v))}
              >
                <SelectTrigger className="w-[120px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="1">LTP</SelectItem>
                  <SelectItem value="2">Quote</SelectItem>
                  <SelectItem value="3">Depth</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {searchResults.length > 0 && (
              <div className="max-h-[300px] overflow-y-auto border rounded-md">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Symbol</TableHead>
                      <TableHead>Exchange</TableHead>
                      <TableHead>Type</TableHead>
                      <TableHead>Expiry</TableHead>
                      <TableHead />
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {searchResults.map((r, i) => (
                      <TableRow key={`${r.symbol}-${r.exchange}-${i}`}>
                        <TableCell className="font-medium text-xs">{r.symbol}</TableCell>
                        <TableCell className="text-xs">{r.exchange}</TableCell>
                        <TableCell className="text-xs">
                          <Badge variant="outline">{r.instrumenttype || 'EQ'}</Badge>
                        </TableCell>
                        <TableCell className="text-xs">{r.expiry ?? '—'}</TableCell>
                        <TableCell>
                          <Button size="sm" variant="outline" onClick={() => handleAddInstrument(r)}>
                            <Plus className="h-3 w-3" />
                          </Button>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowAddDialog(false)}>
              <X className="h-4 w-4 mr-1" />
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ── Tick Chart (symbol + timeframe chosen in the browser; no terminal) ── */}
      {chartOptions.length > 0 && (
        <Card>
          <CardHeader className="pb-3">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <CardTitle className="text-lg flex items-center gap-2">
                <BarChart3 className="h-5 w-5" />
                Tick Chart
              </CardTitle>
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex rounded-md border">
                  {TIMEFRAMES.map((tf) => (
                    <button
                      key={tf.value}
                      type="button"
                      onClick={() => setChartTimeframe(tf.value)}
                      className={`px-2.5 py-1 text-xs font-medium transition-colors ${
                        chartTimeframe === tf.value
                          ? 'bg-primary text-primary-foreground'
                          : 'hover:bg-muted'
                      } ${tf.value === TIMEFRAMES[0].value ? 'rounded-l-md' : ''} ${
                        tf.value === TIMEFRAMES[TIMEFRAMES.length - 1].value ? 'rounded-r-md' : ''
                      }`}
                    >
                      {tf.label}
                    </button>
                  ))}
                </div>
                <Select value={chartSymbol} onValueChange={setChartSymbol}>
                  <SelectTrigger className="w-[min(100vw-2rem,280px)] sm:w-[280px]">
                    <SelectValue placeholder="Select instrument" />
                  </SelectTrigger>
                  <SelectContent>
                    {chartOptions.map((opt) => (
                      <SelectItem key={opt.value} value={opt.value}>
                        {opt.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
          </CardHeader>
          <CardContent>
            {/*
              Keep the chart container mounted while loading. If we swap this div for a spinner,
              chartContainerRef is null and createChart never runs (blank chart + LC warnings).
            */}
            <div className="relative w-full h-[350px]">
              <div ref={chartContainerRef} className="absolute inset-0 w-full h-full" />
              {chartLoading && (
                <div className="absolute inset-0 z-10 flex items-center justify-center bg-background/70">
                  <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
                </div>
              )}
            </div>
            {!chartLoading && selectedChartOption && !selectedChartOption.hasData && (
              <p className="text-center text-sm text-muted-foreground py-4">
                No ticks stored for this symbol yet. Turn on the instrument, start recording, and wait
                for market data.
              </p>
            )}
          </CardContent>
        </Card>
      )}

      {/* ── Export: single CSV | combined CSV | ZIP (one CSV per selected symbol) ── */}
      {exportableOptions.length > 0 && (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-lg flex items-center gap-2">
              <Download className="h-5 w-5" />
              Download tick data
            </CardTitle>
            <div className="text-sm text-muted-foreground space-y-2">
              <p>
                Set the <strong>date range</strong> (local time) for all downloads below.
              </p>
              <ul className="list-disc pl-5 space-y-1">
                <li>
                  <strong>Single CSV</strong> — only the instrument currently selected in the{' '}
                  <em>Tick Chart</em> dropdown (one file).
                </li>
                <li>
                  <strong>Combined CSV</strong> — every <em>checked</em> symbol in one spreadsheet (all
                  rows together).
                </li>
                <li>
                  <strong>ZIP archive</strong> — one <code className="text-xs">.csv</code> file per{' '}
                  <em>checked</em> symbol inside a single <code className="text-xs">.zip</code> (e.g.{' '}
                  <code className="text-xs">NSE_RELIANCE.csv</code>, <code className="text-xs">NFO_NIFTY…csv</code>
                  ).
                </li>
              </ul>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex flex-wrap items-end gap-4">
              <div className="space-y-1">
                <Label htmlFor="export-from">From date</Label>
                <Input
                  id="export-from"
                  type="date"
                  value={exportFromDate}
                  onChange={(e) => setExportFromDate(e.target.value)}
                  className="w-[11rem]"
                />
              </div>
              <div className="space-y-1">
                <Label htmlFor="export-to">To date</Label>
                <Input
                  id="export-to"
                  type="date"
                  value={exportToDate}
                  onChange={(e) => setExportToDate(e.target.value)}
                  className="w-[11rem]"
                />
              </div>
              <div className="flex flex-col gap-2 w-full">
                <Label className="text-xs font-medium text-muted-foreground uppercase tracking-wide">
                  Chart symbol (single CSV)
                </Label>
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={
                      exportBusy ||
                      !chartSymbol ||
                      !chartOptions.find((o) => o.value === chartSymbol)?.hasData
                    }
                    onClick={() => void handleDownloadSingleCsv()}
                  >
                    {exportBusy ? (
                      <Loader2 className="h-4 w-4 animate-spin mr-1" />
                    ) : (
                      <FileText className="h-4 w-4 mr-1" />
                    )}
                    Download single CSV
                  </Button>
                  <span className="text-xs text-muted-foreground self-center max-w-md">
                    Uses: {chartSymbol || '—'} (from chart dropdown)
                  </span>
                </div>
                <Label className="text-xs font-medium text-muted-foreground uppercase tracking-wide pt-1">
                  Checked symbols (combined CSV &amp; ZIP)
                </Label>
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    variant="default"
                    size="sm"
                    disabled={exportBusy || exportSelected.length === 0}
                    onClick={() => void handleDownloadExport('combined')}
                  >
                    {exportBusy ? (
                      <Loader2 className="h-4 w-4 animate-spin mr-1" />
                    ) : (
                      <Download className="h-4 w-4 mr-1" />
                    )}
                    Download combined CSV
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={exportBusy || exportSelected.length === 0}
                    onClick={() => void handleDownloadExport('zip')}
                  >
                    {exportBusy ? (
                      <Loader2 className="h-4 w-4 animate-spin mr-1" />
                    ) : (
                      <Archive className="h-4 w-4 mr-1" />
                    )}
                    Download ZIP (separate CSV per symbol)
                  </Button>
                  <Button type="button" variant="outline" size="sm" onClick={handleSelectAllExport}>
                    Select all
                  </Button>
                  <Button type="button" variant="outline" size="sm" onClick={handleClearExportSelection}>
                    Clear
                  </Button>
                </div>
              </div>
            </div>
            <div className="rounded-md border max-h-[220px] overflow-y-auto p-3 space-y-2">
              {exportableOptions.map((opt) => (
                <label
                  key={opt.value}
                  className="flex items-center gap-2 text-sm cursor-pointer hover:bg-muted/50 rounded px-1 py-0.5"
                >
                  <Checkbox
                    checked={exportSelected.includes(opt.value)}
                    onCheckedChange={(c) => toggleExportKey(opt.value, c === true)}
                  />
                  <span>{opt.label}</span>
                </label>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      {/* ── Quick Add Chain Dialog ── */}
      <Dialog open={showChainDialog} onOpenChange={setShowChainDialog}>
        <DialogContent className="sm:max-w-[480px]">
          <DialogHeader>
            <DialogTitle>Quick Add Chain</DialogTitle>
            <DialogDescription>
              Add an entire option or futures chain in one click.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label>Underlying</Label>
                <Input
                  placeholder="e.g. NIFTY"
                  value={chainUnderlying}
                  onChange={(e) => {
                    setChainUnderlying(e.target.value.toUpperCase())
                  }}
                  onBlur={() => handleLoadExpiries(chainUnderlying)}
                />
              </div>
              <div className="space-y-1">
                <Label>Exchange</Label>
                <Select value={chainExchange} onValueChange={setChainExchange}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="NFO">NFO</SelectItem>
                    <SelectItem value="BFO">BFO</SelectItem>
                    <SelectItem value="MCX">MCX</SelectItem>
                    <SelectItem value="CDS">CDS</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label>Instrument Type</Label>
                <Select value={chainType} onValueChange={setChainType}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="FUT">Futures</SelectItem>
                    <SelectItem value="CE">Call Options (CE)</SelectItem>
                    <SelectItem value="PE">Put Options (PE)</SelectItem>
                    <SelectItem value="CEPE">Both CE + PE</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Mode</Label>
                <Select value={String(chainMode)} onValueChange={(v) => setChainMode(Number(v))}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="1">LTP</SelectItem>
                    <SelectItem value="2">Quote</SelectItem>
                    <SelectItem value="3">Depth</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            {chainType !== 'FUT' && (
              <>
                <div className="space-y-1">
                  <Label>Expiry</Label>
                  {availableExpiries.length > 0 ? (
                    <Select value={chainExpiry} onValueChange={setChainExpiry}>
                      <SelectTrigger>
                        <SelectValue placeholder="Select expiry" />
                      </SelectTrigger>
                      <SelectContent>
                        {availableExpiries.map((exp) => (
                          <SelectItem key={exp} value={exp}>
                            {exp}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  ) : (
                    <Input
                      placeholder="e.g. 24-APR-26 (type underlying first)"
                      value={chainExpiry}
                      onChange={(e) => setChainExpiry(e.target.value)}
                    />
                  )}
                </div>
                <div className="space-y-1">
                  <Label>Strike Selection</Label>
                  <Select
                    value={chainStrikeMode}
                    onValueChange={(v) => setChainStrikeMode(v as 'all' | 'range')}
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="all">All available strikes</SelectItem>
                      <SelectItem value="range">ATM ± N strikes</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                {chainStrikeMode === 'range' && (
                  <div className="space-y-1">
                    <Label>ATM ± {chainATMRange} strikes ({chainATMRange * 2 + 1} total per side)</Label>
                    <Input
                      type="range"
                      min={1}
                      max={20}
                      value={chainATMRange}
                      onChange={(e) => setChainATMRange(Number(e.target.value))}
                      className="w-full"
                    />
                  </div>
                )}
              </>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowChainDialog(false)}>
              Cancel
            </Button>
            <Button onClick={handleAddChain} disabled={chainAdding || !chainUnderlying}>
              {chainAdding ? <Loader2 className="h-4 w-4 animate-spin mr-1" /> : <Plus className="h-4 w-4 mr-1" />}
              Add Chain
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ── Settings Dialog ── */}
      <Dialog open={showSettings} onOpenChange={setShowSettings}>
        <DialogContent className="sm:max-w-[400px]">
          <DialogHeader>
            <DialogTitle>Tick Data Settings</DialogTitle>
            <DialogDescription>Configure retention and recording behavior.</DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="space-y-2">
              <Label>Retention (days)</Label>
              <Input
                type="number"
                min={1}
                max={365}
                value={retentionInput}
                onChange={(e) => setRetentionInput(Number(e.target.value))}
              />
              <p className="text-xs text-muted-foreground">
                Tick data older than this will be automatically deleted daily at 00:30 IST.
              </p>
            </div>
            <div className="flex items-center justify-between">
              <Label>Auto-start with market hours</Label>
              <Switch
                checked={settings?.auto_start ?? true}
                onCheckedChange={handleToggleAutoStart}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowSettings(false)}>
              Cancel
            </Button>
            <Button onClick={handleSaveSettings}>Save</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
