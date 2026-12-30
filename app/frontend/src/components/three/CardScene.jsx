import { useEffect, useRef, useState } from 'react'
import StaticCards from './StaticCards'

let webglSupport = null

function hasWebgl() {
  if (webglSupport === null) {
    try {
      const canvas = document.createElement('canvas')
      const context = canvas.getContext('webgl2') || canvas.getContext('webgl')
      webglSupport = Boolean(context)
      context?.getExtension('WEBGL_lose_context')?.loseContext()
    } catch {
      webglSupport = false
    }
  }
  return webglSupport
}

/** Scène décorative : les mêmes informations figurent toujours en texte dans la page. */
export default function CardScene({ mode, cards, active = 0, label }) {
  const host = useRef(null)
  const scene = useRef(null)
  const latest = useRef(null)
  const [fallback, setFallback] = useState(() => !hasWebgl())
  const sources = cards.map(card => card.source).join(',')
  latest.current = { cards, active }

  useEffect(() => {
    if (fallback || !sources) return undefined
    let cancelled = false
    import('./scene')
      .then(({ createCardScene }) => {
        if (cancelled) return
        scene.current = createCardScene({ host: host.current, mode, ...latest.current, onLost: () => setFallback(true) })
      })
      .catch(() => { if (!cancelled) setFallback(true) })
    return () => {
      cancelled = true
      scene.current?.dispose()
      scene.current = null
    }
  }, [fallback, mode, sources])

  useEffect(() => { scene.current?.update({ cards, active }) }, [cards, active])

  if (!cards.length) return null
  return <div ref={host} className={`card-scene card-scene-${mode}`} role="img" aria-label={label}>
    {fallback && <StaticCards mode={mode} cards={cards} active={active} />}
  </div>
}
