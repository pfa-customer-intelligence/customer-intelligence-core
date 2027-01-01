import { useEffect, useRef, useState } from 'react'
import { fetchRun, startCopilotRun } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { SOURCES, Status, formatDate, scopedSources } from '../components/DataDisplay'
import { Code, SimulatedBadge } from '../components/ProposalDisplay'

const FINAL = ['succeeded', 'failed']
const POLL_MS = 1500
const POLL_RETRIES = 3
const DEFAULT_LIMITS = { copilot_max_rows: 200, copilot_statement_timeout_seconds: 10, copilot_max_question_chars: 1000 }
const CHART_POINTS = 30
const number = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 })

function launchError(err) {
  if (err.status === 409) return 'Une question est déjà en cours d’analyse : attendez sa fin avant d’en poser une autre.'
  if (err.status === 403) return 'Accès refusé : votre rôle ou votre périmètre de données ne permet pas d’utiliser le Copilot.'
  if (err.status === 404) return 'La question à préciser est introuvable ou hors de votre périmètre : posez une nouvelle question.'
  if (err.status === 422) return 'Question vide ou trop longue.'
  if (err.status === 503) return 'Base applicative indisponible. Réessayez plus tard.'
  return err.message || 'Erreur lors du lancement de l’analyse.'
}

function looksLikeIdentifier(value) {
  return typeof value === 'string' && value.length > 18 && !/\s/.test(value)
}

// Identifiant long : jamais coupé ni débordant ; tronqué avec l'identifiant complet en info-bulle.
function LongIdent({ value }) {
  return <span className="ident-clip" title={value}>{value}</span>
}

function Cell({ value }) {
  if (value === null || value === undefined) return <span className="missing">Indisponible</span>
  if (typeof value === 'number') return number.format(value)
  if (typeof value === 'boolean') return value ? 'vrai' : 'faux'
  if (looksLikeIdentifier(value)) return <LongIdent value={value} />
  return value
}

function shortLabel(value) {
  const text = String(value)
  return text.length > 22 ? `${text.slice(0, 21)}…` : text
}

function Chart({ chart }) {
  const points = chart.points.slice(0, CHART_POINTS)
  const values = points.map(point => point.y)
  const low = Math.min(0, ...values)
  const high = Math.max(0, ...values)
  const span = high - low || 1
  const note = <>
    {chart.points.length > points.length && <p className="card-meta">{points.length} premières valeurs tracées sur {chart.points.length} lignes renvoyées.</p>}
    {chart.missing > 0 && <p className="card-meta">{chart.missing} ligne(s) sans valeur non tracée(s) : une valeur absente n’est jamais comptée comme zéro.</p>}
    {chart.truncated && <p className="card-meta chart-warning">Graphique partiel : le résultat est tronqué.</p>}
  </>
  if (chart.type === 'bar') {
    const row = 26
    const height = points.length * row + 8
    const left = 170
    const width = 640
    const scale = value => left + ((value - low) / span) * (width - left - 80)
    return <figure className="copilot-chart">
      <figcaption>{chart.y} par {chart.x}</figcaption>
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`Barres : ${chart.y} par ${chart.x}`}>
        {points.map((point, index) => {
          const y = index * row + 4
          const start = scale(Math.min(0, point.y))
          const end = scale(Math.max(0, point.y))
          return <g key={index}>
            <title>{`${point.x} : ${number.format(point.y)}`}</title>
            <text x={left - 8} y={y + 15} textAnchor="end" className="chart-label">{shortLabel(point.x)}</text>
            <rect x={start} y={y} width={Math.max(1, end - start)} height={row - 8} rx="3" className="chart-mark" />
            <text x={end + 6} y={y + 15} className="chart-value">{number.format(point.y)}</text>
          </g>
        })}
      </svg>
      {note}
    </figure>
  }
  const width = 640
  const height = 240
  const pad = { left: 70, right: 20, top: 16, bottom: 36 }
  const x = index => pad.left + (points.length === 1 ? (width - pad.left - pad.right) / 2 : index * (width - pad.left - pad.right) / (points.length - 1))
  const y = value => pad.top + (1 - (value - low) / span) * (height - pad.top - pad.bottom)
  const path = points.map((point, index) => `${x(index)},${y(point.y)}`).join(' ')
  return <figure className="copilot-chart">
    <figcaption>{chart.y} selon {chart.x}</figcaption>
    <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`Courbe : ${chart.y} selon ${chart.x}`}>
      <line x1={pad.left} x2={width - pad.right} y1={y(low)} y2={y(low)} className="chart-axis" />
      <text x={pad.left - 8} y={y(high) + 4} textAnchor="end" className="chart-label">{number.format(high)}</text>
      <text x={pad.left - 8} y={y(low) + 4} textAnchor="end" className="chart-label">{number.format(low)}</text>
      <polyline points={path} className="chart-line" />
      {points.map((point, index) => <circle key={index} cx={x(index)} cy={y(point.y)} r="4" className="chart-mark"><title>{`${point.x} : ${number.format(point.y)}`}</title></circle>)}
      <text x={x(0)} y={height - 10} textAnchor={points.length === 1 ? 'middle' : 'start'} className="chart-label">{String(points[0].x).slice(0, 10)}</text>
      {points.length > 1 && <text x={x(points.length - 1)} y={height - 10} textAnchor="end" className="chart-label">{String(points[points.length - 1].x).slice(0, 10)}</text>}
    </svg>
    {note}
  </figure>
}

function Context({ context }) {
  const period = context.period || {}
  return <dl className="detail-grid copilot-context">
    <div><dt>Source</dt><dd>{context.source_label}</dd></div>
    <div><dt>Lot publié</dt><dd><LongIdent value={context.batch_id} /></dd></div>
    <div><dt>Publication</dt><dd>{formatDate(context.published_at)}</dd></div>
    <div><dt>Origine</dt><dd>{context.origin_label}</dd></div>
    <div><dt>Fraîcheur</dt><dd><Status status={context.freshness} /></dd></div>
    <div className="wide"><dt>Population</dt><dd>{context.population}</dd></div>
    <div className="wide"><dt>Période</dt><dd>
      {period.label && <span className="block">{period.label} ({period.dated_objects.map((name, index) => <span key={name}>{index > 0 && ', '}<Code value={name} /></span>)})</span>}
      {period.snapshot_label && <span className="block">{period.snapshot_label} ({period.snapshot_objects.map((name, index) => <span key={name}>{index > 0 && ', '}<Code value={name} /></span>)})</span>}
    </dd></div>
    <div className="wide"><dt>Filtres de la requête</dt><dd>{context.filters.length ? context.filters.map((filter, index) => <code key={index} className="inline-sql">{filter}</code>) : 'Aucun filtre ajouté par la requête'}</dd></div>
    <div className="wide"><dt>Lignes</dt><dd>{context.rows_label}</dd></div>
  </dl>
}

function Section({ section }) {
  const context = section.context
  return <section className="panel copilot-section" aria-label={`Résultat ${section.source_label}`}>
    <div className="panel-heading">
      <h2>{section.source_label}</h2>
      <span className="badge-row">{context && <SimulatedBadge simulated={context.simulated} />}{section.status === 'empty' && <span className="data-status">Résultat vide</span>}{section.status === 'error' && <span className="data-status error">Erreur</span>}</span>
    </div>
    {section.message && <div role={section.status === 'error' ? 'alert' : 'status'} className={`alert ${section.status === 'error' ? 'error' : 'warning'}`}>{section.message}</div>}
    {context && <Context context={context} />}
    {context?.note && <p className="card-meta">{context.note}</p>}
    {context?.truncated && <div role="status" className="alert warning">Résultat tronqué : au moins {context.truncation.at_least} lignes, seules les {context.truncation.shown} premières sont affichées. Aucun total n’est calculé.</div>}
    {section.status === 'answered' && <>
      <h3 className="sub-heading">Commentaire</h3>
      {section.comment ? <p className="quote">{section.comment}</p> : <p className="muted">{section.comment_message}</p>}
      {section.chart && <Chart chart={section.chart} />}
      <div className="table-wrap"><table className="data-table copilot-table">
        <thead><tr>{section.columns.map(column => <th key={column}>{column}</th>)}</tr></thead>
        <tbody>{section.rows.map((row, index) => <tr key={index}>{row.map((value, cell) => <td key={cell}><Cell value={value} /></td>)}</tr>)}</tbody>
      </table></div>
    </>}
    {section.sql && <details className="sql-block"><summary>Requête SQL validée</summary><pre className="code">{section.sql}</pre></details>}
  </section>
}

function Limits({ limits }) {
  const values = { ...DEFAULT_LIMITS, ...(limits || {}) }
  return <p className="card-meta copilot-limits">
    Lecture seule sur les vues approuvées de vos sources, une source par requête, jamais additionnées entre elles. Au plus {values.copilot_max_rows} lignes
    par source, {values.copilot_statement_timeout_seconds} s par requête, {values.copilot_max_question_chars} caractères par question, une analyse à la fois.
    Le Copilot n’approuve aucune offre.
  </p>
}

export default function Copilot() {
  const { profile } = useAuth()
  const allowed = scopedSources(profile)
  const [question, setQuestion] = useState('')
  const [precision, setPrecision] = useState('')
  const [run, setRun] = useState(null)
  const [error, setError] = useState(null)
  const [submitting, setSubmitting] = useState(false)
  const timer = useRef(null)
  const controller = useRef(null)
  const running = submitting || (run && !FINAL.includes(run.status))

  // Démontage : plus aucune requête en vol ni relance programmée.
  useEffect(() => () => { clearTimeout(timer.current); controller.current?.abort() }, [])

  function poll(runId, failures = 0) {
    clearTimeout(timer.current)
    controller.current?.abort()
    const current = new AbortController()
    controller.current = current
    fetchRun(runId, current.signal)
      .then(data => {
        if (current.signal.aborted) return
        setRun(data)
        if (!FINAL.includes(data.status)) timer.current = setTimeout(() => poll(runId), POLL_MS)
      })
      .catch(err => {
        if (current.signal.aborted) return
        // Erreur passagère : quelques relances espacées ; sinon suivi abandonné et formulaire rendu.
        if (err.status !== 404 && failures < POLL_RETRIES) {
          timer.current = setTimeout(() => poll(runId, failures + 1), POLL_MS * 2 ** (failures + 1))
          return
        }
        setRun(null)
        setError(err.status === 404 ? 'Analyse introuvable ou hors de votre périmètre.' : 'Suivi de l’analyse impossible : rechargez la page ou reposez la question.')
      })
  }

  async function launch(text, previousRunId) {
    setSubmitting(true)
    setError(null)
    try {
      const started = await startCopilotRun(text, previousRunId)
      setRun({ run_id: started.run_id, status: started.status, question: text })
      setPrecision('')
      poll(started.run_id)
    } catch (err) {
      setError(launchError(err))
    } finally {
      setSubmitting(false)
    }
  }

  function submit(e) {
    e.preventDefault()
    if (question.trim()) launch(question.trim())
  }

  function answer(e) {
    e.preventDefault()
    if (precision.trim()) launch(precision.trim(), run.run_id)
  }

  const result = run?.result
  const outcome = result?.outcome
  return (
    <div className="page copilot-page">
      <h1>Copilot d’analyse</h1>
      <p className="muted">Posez une question sur les données de vos sources ({allowed.map(source => SOURCES[source]).join(', ') || 'aucune'}). Le Copilot écrit une requête SQL, la contrôle puis l’exécute en lecture seule ; population, période, filtres, fraîcheur et troncature sont produits à partir des données, pas par le modèle.</p>

      <form className="panel copilot-form" onSubmit={submit}>
        <label htmlFor="copilot-question">Question</label>
        <textarea id="copilot-question" value={question} maxLength={DEFAULT_LIMITS.copilot_max_question_chars} rows={3}
          placeholder="Exemple : nombre de clients Telco et charge mensuelle moyenne par type de contrat"
          onChange={e => setQuestion(e.target.value)} disabled={running} />
        <div className="copilot-form-footer">
          <span className="card-meta">{question.length} / {DEFAULT_LIMITS.copilot_max_question_chars}</span>
          <button className="btn-primary" type="submit" disabled={running || !question.trim()}>Analyser</button>
        </div>
        <Limits limits={run?.limits} />
      </form>

      {error && <div role="alert" className="alert error">{error}</div>}
      {run && <div className="copilot-run">
        {run.question && <p className="copilot-question"><strong>Question :</strong> {run.question}</p>}
        {!FINAL.includes(run.status) && <p role="status" className="alert info">{run.status === 'queued' ? 'Analyse en file d’attente…' : 'Analyse en cours : cadrage, requête contrôlée, exécution…'}</p>}
        {run.status === 'failed' && !(result?.sections || []).some(section => section.message && section.message === run.error_message) && <div role="alert" className="alert error">{run.error_message || 'Analyse interrompue sans résultat.'}</div>}
        {outcome === 'refused' && <div role="alert" className="alert warning">{result.message}</div>}
        {outcome === 'clarification_needed' && <form className="panel copilot-form" onSubmit={answer}>
          <label htmlFor="copilot-precision">Précision demandée : {result.clarification_question}</label>
          <textarea id="copilot-precision" value={precision} rows={2} maxLength={DEFAULT_LIMITS.copilot_max_question_chars}
            onChange={e => setPrecision(e.target.value)} disabled={running} />
          <div className="copilot-form-footer"><span className="card-meta">La question d’origine et votre précision sont analysées ensemble.</span>
            <button className="btn-primary" type="submit" disabled={running || !precision.trim()}>Préciser</button></div>
        </form>}
        {result?.sections?.length > 1 && <p className="card-meta">Une section par source : les résultats ne sont ni additionnés ni comparés entre sources.</p>}
        {(result?.sections || []).map(section => <Section key={section.source} section={section} />)}
      </div>}
    </div>
  )
}
