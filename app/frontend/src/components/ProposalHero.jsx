import { useMemo } from 'react'
import CardHero from './CardHero'
import { ratio } from './ProposalDisplay'
import { formatValue } from './DataDisplay'
import { CARD_STYLES } from './three/cardStyles'

// Part maximale de la carte détachée quand la probabilité vaut 1.
const EROSION_FACTOR = 0.42
const MAX_TITLE_LENGTH = 16

const STATUS_TEXT = {
  preparee: 'L’agent a préparé une offre, pas encore soumise à la décision du manager.',
  en_attente: 'L’agent a préparé une offre. La décision revient au manager.',
  approuvee: 'L’accord du manager est enregistré : la carte se reforme.',
  refusee: 'Le manager a refusé cette offre.',
  a_reexaminer: 'Le manager a demandé un réexamen de cette offre.',
}

function shorten(value) {
  return value.length > MAX_TITLE_LENGTH ? `${value.slice(0, MAX_TITLE_LENGTH - 4)}…` : value
}

/** Carte du client : elle s'effrite selon la probabilité et se reforme une fois l'offre approuvée. */
export default function ProposalHero({ proposal }) {
  const { source, status, customer_key: customerKey, scores } = proposal
  const probability = typeof scores?.probability === 'number' ? scores.probability : null
  const clv = scores?.revenue_clv
  const hasClv = typeof clv === 'number'
  const unit = scores?.amount_unit === 'source' ? 'unité de la source' : scores?.amount_unit
  const identifier = customerKey.slice(customerKey.indexOf(':') + 1)
  const approved = status === 'approuvee'
  const { label, name } = CARD_STYLES[source]
  const valueText = hasClv ? `Valeur ${formatValue(clv)}` : 'Valeur non disponible'

  const cards = useMemo(() => [{
    source, title: identifier, line1: `Client ${name}`, line2: valueText,
    erosion: approved || probability === null ? 0 : probability * EROSION_FACTOR,
  }], [source, identifier, name, valueText, approved, probability])

  const riskText = ratio(probability)
  return <CardHero mode="client" chip={`Proposition de rétention · ${name}`} source={source} title={`Client ${shorten(identifier)}`} tooltip={customerKey}
    text={STATUS_TEXT[status] || 'Proposition de rétention.'} cards={cards} active={0}
    sceneLabel={`Carte ${label} du client ${identifier}, ${valueText}. ${approved ? 'Offre approuvée : la carte est entière.' : probability === null ? 'Probabilité de churn indisponible : la carte est entière.' : `La carte s’effrite selon la probabilité de churn, ${riskText}.`}`}
    ring={{ value: probability, text: new Intl.NumberFormat('fr-FR', { style: 'percent', maximumFractionDigits: 0 }).format(probability ?? 0), label: `Probabilité de churn : ${riskText}` }}
    figures={[
      { value: hasClv ? formatValue(clv) : 'Indisponible', label: `CLV de revenu${hasClv && unit ? ` (${unit})` : ''}`, missing: !hasClv },
      { value: riskText, label: 'probabilité de churn', accent: probability !== null, missing: probability === null },
    ]} />
}
