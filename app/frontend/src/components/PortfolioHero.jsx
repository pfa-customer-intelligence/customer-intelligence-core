import { useEffect, useMemo, useState } from 'react'
import CardHero from './CardHero'
import { SOURCES, Status, formatDate, formatValue, labelOrigin } from './DataDisplay'
import { describeSource, percent, rateReference } from './portfolio'
import { CARD_STYLES, cardGradient } from './three/cardStyles'

function Breakdown({ breakdown }) {
  return <section className="panel hero-panel">
    <h2>{breakdown.title}</h2>
    {breakdown.rows.map(row => <div className="share" key={row.label}>
      <div><span>{row.label}</span><b>{percent(row.share)}</b></div>
      <div className="share-track"><div className={row.loss ? 'share-bar loss' : 'share-bar'} style={{ width: `${100 * row.share}%` }} /></div>
    </div>)}
    <p className="card-meta">Calculé sur {formatValue(breakdown.population)} clients.</p>
    {breakdown.hidden > 0 && <p className="card-meta">{breakdown.hidden} autre(s) segment(s) dans les sorties des modèles.</p>}
  </section>
}

function Provenance({ item, report }) {
  const { rate } = item
  return <section className="panel hero-panel">
    <div className="panel-heading"><h2>D’où vient ce taux</h2><Status status={rate.value === null ? 'unavailable' : rate.status} /></div>
    <dl className="provenance">
      <div><dt>Source</dt><dd>{SOURCES[item.source]} · {labelOrigin(report.data_origin)}</dd></div>
      <div><dt>Lot</dt><dd>{report.batch_id}, publié le {formatDate(report.published_at)}</dd></div>
      {rate.value !== null && <>
        <div><dt>Indicateur</dt><dd>{rate.title}</dd></div>
        <div><dt>Calculé sur</dt><dd>{formatValue(rate.denominator)} clients</dd></div>
        <div><dt>Référence</dt><dd>{rateReference(rate)}</dd></div>
        {rate.horizon && <div><dt>Horizon</dt><dd>{rate.horizon}</dd></div>}
      </>}
    </dl>
  </section>
}

/** Tête du tableau de bord : une carte par source autorisée. `reports` est nul tant que l'API n'a pas répondu. */
export default function PortfolioHero({ sources, reports, failed, filteredSource }) {
  const [selected, setSelected] = useState(sources[0])
  useEffect(() => { if (filteredSource) setSelected(filteredSource) }, [filteredSource])

  const items = useMemo(() => sources.map(source => {
    const pendingReason = failed ? 'request_failed' : reports ? 'filtered_out' : 'loading'
    return describeSource(source, reports?.find(report => report.source === source), pendingReason)
  }), [sources, reports, failed])
  const cards = useMemo(() => items.map(item => item.card), [items])
  const active = Math.max(0, sources.indexOf(selected))
  const item = items[active]
  const report = reports?.find(row => row.source === item.source)
  const { rate } = item
  const known = rate.value !== null
  const rateText = known ? percent(rate.value) : item.missing

  return <CardHero mode="portfolio" chip={`Portefeuille ${CARD_STYLES[item.source].name}`} source={item.source} title={item.title} text={item.text}
    cards={cards} active={active}
    sceneLabel={`${cards.length} carte(s) en 3D, une par source autorisée. Carte active : ${CARD_STYLES[item.source].label}, ${item.card.line1}, ${item.card.line2}.${known ? ' La carte s’effrite à hauteur de ce taux.' : ' La carte reste entière.'}`}
    ring={{ value: rate.value, text: rateText, label: known ? `${rateText} ${item.lostLabel}` : item.missing }}
    figures={[
      { value: formatValue(item.customers), label: 'clients', missing: typeof item.customers !== 'number' },
      ...(item.partial ? [{ value: formatValue(rate.denominator), label: 'dans le calcul du taux' }] : []),
      known && rate.lost !== null
        ? { value: formatValue(rate.lost), label: item.lostLabel, accent: true }
        : { value: known ? rateText : item.missing, label: item.lostLabel, accent: known, missing: !known },
    ]}
    aside={report?.batch_id && <Provenance item={item} report={report} />}
    footer={<div className="source-tabs" role="group" aria-label="Portefeuille">
      {items.map((entry, index) => <button key={entry.source} type="button" aria-pressed={index === active} onClick={() => setSelected(entry.source)}>
        <i style={{ background: cardGradient(entry.source) }} aria-hidden="true" />{CARD_STYLES[entry.source].label}
      </button>)}
    </div>}>
    {item.breakdown && <Breakdown breakdown={item.breakdown} />}
  </CardHero>
}
