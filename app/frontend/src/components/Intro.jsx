import { useEffect, useMemo, useRef } from 'react'
import { SOURCES } from './DataDisplay'
import CardScene from './three/CardScene'
import { CARD_STYLES } from './three/cardStyles'

const STORAGE_KEY = 'cic-intro'
const LETTER_START = 0.25
const LETTER_STEP = 0.055
const WORDS = [{ text: 'Customer', offset: 0 }, { text: 'Intelligence', offset: 8 }]

let seen = false

export function introSeen() {
  try {
    return seen || sessionStorage.getItem(STORAGE_KEY) === 'vue'
  } catch {
    return seen
  }
}

function markIntroSeen() {
  seen = true
  try {
    sessionStorage.setItem(STORAGE_KEY, 'vue')
  } catch {
    // Stockage refusé : l'intro reste masquée jusqu'au prochain chargement de la page.
  }
}

export default function Intro({ sources, themeButton, onEnter }) {
  const dialog = useRef(null)
  const cards = useMemo(() => sources.map(source => ({ source, title: CARD_STYLES[source].label, line1: SOURCES[source], line2: '' })), [sources])

  useEffect(() => {
    markIntroSeen()
    dialog.current?.focus({ preventScroll: true })
    const onKeyDown = event => { if (event.key === 'Escape') onEnter() }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onEnter])

  return <div ref={dialog} tabIndex={-1} className="intro" role="dialog" aria-modal="true" aria-label="Introduction">
    <CardScene mode="intro" cards={cards} label={`Cartes des portefeuilles : ${cards.map(card => card.title).join(', ')}.`} />
    <div className="intro-theme">{themeButton}</div>
    <h1 aria-label="Customer Intelligence">{WORDS.map(word => <span className="intro-word" key={word.text} aria-hidden="true">
      {[...word.text].map((letter, index) => <span key={index} className="intro-letter" style={{ animationDelay: `${LETTER_START + (index + word.offset) * LETTER_STEP}s` }}>{letter}</span>)}
    </span>)}</h1>
    <div className="intro-enter">
      <p>Voir qui part. Retenir ceux qui comptent.</p>
      <button type="button" className="btn-primary" onClick={onEnter}>Entrer dans la plateforme</button>
    </div>
  </div>
}
