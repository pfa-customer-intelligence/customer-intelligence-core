import { useOutletContext } from 'react-router-dom'
import CardScene from './three/CardScene'
import { cardGradient } from './three/cardStyles'

const RING_RADIUS = 50
const RING_LENGTH = 2 * Math.PI * RING_RADIUS

function Ring({ value, text, label }) {
  const known = typeof value === 'number'
  return <div className="ring">
    <svg viewBox="0 0 120 120" role="img" aria-label={label}>
      <circle className="ring-track" cx="60" cy="60" r={RING_RADIUS} />
      {known && value > 0 && <circle className="ring-value" cx="60" cy="60" r={RING_RADIUS} strokeDasharray={`${value * RING_LENGTH} ${RING_LENGTH}`} transform="rotate(-90 60 60)" />}
    </svg>
    <b aria-hidden="true">{known ? text : '—'}</b>
  </div>
}

/** Bloc de tête : titre, carte 3D, anneau et chiffres clés. `figures` : [{ value, label, accent }]. */
export default function CardHero({ mode, chip, source, title, tooltip, text, cards, active, sceneLabel, ring, figures, children, footer, aside }) {
  const { introOpen } = useOutletContext()
  return <section className={`hero hero-${mode}`}>
    <div className="hero-copy">
      <div className="hero-heading">
        <span className="hero-chip"><i style={{ background: cardGradient(source) }} aria-hidden="true" />{chip}</span>
        <h1 title={tooltip}>{title}</h1>
        <p>{text}</p>
      </div>
      <div className="hero-stage">{!introOpen && <CardScene mode={mode} cards={cards} active={active} label={sceneLabel} />}</div>
      <div className="hero-details">
        <div className="hero-figures">
          <Ring {...ring} />
          <dl>{figures.map(figure => <div key={figure.label} className={figure.accent ? 'accent' : undefined}><dt>{figure.label}</dt><dd className={figure.missing ? 'figure-missing' : undefined}>{figure.value}</dd></div>)}</dl>
        </div>
        {children}
      </div>
      {footer}
    </div>
    {aside && <div className="hero-aside">{aside}</div>}
  </section>
}
