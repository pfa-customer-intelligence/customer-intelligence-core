import { CARD_STYLES, cardGradient } from './cardStyles'

// Remplace la scène quand WebGL est absent : carte entière, bande d'accent à hauteur de la perte.
export default function StaticCards({ mode, cards, active }) {
  const shown = mode === 'intro' ? cards : cards.slice(active, active + 1)
  return <div className="static-cards">
    {shown.map(card => <div key={card.source} className="static-card" style={{ background: cardGradient(card.source), color: CARD_STYLES[card.source].ink }}>
      {card.erosion > 0 && <span className="static-card-loss" style={{ width: `${100 * card.erosion}%` }} />}
      <span className="static-card-brand">Customer Intelligence</span>
      <span className="static-card-chip" />
      <strong className="static-card-title">{card.title}</strong>
      <span className="static-card-lines"><span>{card.line1}</span><span>{card.line2}</span></span>
    </div>)}
  </div>
}
