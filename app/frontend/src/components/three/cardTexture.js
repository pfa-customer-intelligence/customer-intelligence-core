import { CanvasTexture, SRGBColorSpace } from 'three'
import { CARD_STYLES } from './cardStyles'

const WIDTH = 1712
const HEIGHT = 1080
const MARGIN = 100
const TITLE = 'Unbounded, sans-serif'
const TEXT = '"Plus Jakarta Sans", sans-serif'

// Polices dessinées sur la carte : à charger avant le rendu définitif des textures.
export const CARD_FONTS = ['700 84px Unbounded', '600 46px Unbounded', '500 44px "Plus Jakarta Sans"']

// Un identifiant long est tronqué sur la carte ; la page affiche toujours l'identifiant complet.
function fitText(context, text, maxWidth) {
  if (context.measureText(text).width <= maxWidth) return text
  let end = text.length
  while (end > 1 && context.measureText(`${text.slice(0, end)}…`).width > maxWidth) end -= 1
  return `${text.slice(0, end)}…`
}

function arcs(context, x, y, radii, start, end) {
  radii.forEach(radius => {
    context.beginPath()
    context.arc(x, y, radius, start, end)
    context.stroke()
  })
}

function drawRing(context) {
  const gradient = context.createConicGradient ? context.createConicGradient(0, 1150, 400) : context.createLinearGradient(960, 210, 1340, 590)
  const stops = ['#FFC21A', '#FF9500', '#A78BFA', '#EDE9FE', '#FF9500', '#FFC21A']
  stops.forEach((color, index) => gradient.addColorStop(index / (stops.length - 1), color))
  context.strokeStyle = gradient
  context.lineWidth = 58
  arcs(context, 1150, 400, [170], 0, 2 * Math.PI)
  context.lineWidth = 12
  arcs(context, 1150, 400, [96], 0, 2 * Math.PI)
}

function drawSimOutline(context) {
  context.globalAlpha = 0.65
  context.lineWidth = 5
  context.lineJoin = 'round'
  context.beginPath()
  context.moveTo(96, 306)
  ;[[352, 306], [394, 348], [394, 574], [96, 574]].forEach(([x, y]) => context.lineTo(x, y))
  context.closePath()
  context.stroke()
  context.globalAlpha = 1
}

export function createCardTexture({ source, title, line1, line2 }) {
  const style = CARD_STYLES[source]
  const canvas = document.createElement('canvas')
  canvas.width = WIDTH
  canvas.height = HEIGHT
  const context = canvas.getContext('2d')

  const background = context.createLinearGradient(0, 0, WIDTH, HEIGHT)
  background.addColorStop(0, style.gradient[0])
  background.addColorStop(0.55, style.gradient[1])
  background.addColorStop(1, style.gradient[2])
  context.fillStyle = background
  context.fillRect(0, 0, WIDTH, HEIGHT)

  context.strokeStyle = style.ink
  context.globalAlpha = 0.2
  context.lineWidth = 3
  arcs(context, 1560, 1120, Array.from({ length: 19 }, (_, index) => 140 + index * 74), 0, 2 * Math.PI)
  context.globalAlpha = 1
  if (style.ring) drawRing(context)

  context.fillStyle = style.ink
  context.font = `600 46px ${TITLE}`
  context.fillText('Customer Intelligence', MARGIN, 150)
  context.font = `700 84px ${TITLE}`
  context.fillText(fitText(context, title, 1000), MARGIN - 4, 800)
  context.font = `500 44px ${TEXT}`
  context.fillText(line1, MARGIN, 946)
  context.fillText(line2, MARGIN + Math.max(420, context.measureText(line1).width + 90), 946)

  context.strokeStyle = style.ink
  context.lineWidth = 9
  context.lineCap = 'round'
  arcs(context, 430, 440, [30, 56, 82], -0.72, 0.72)
  if (style.sim) drawSimOutline(context)

  const texture = new CanvasTexture(canvas)
  texture.colorSpace = SRGBColorSpace
  texture.anisotropy = 8
  return texture
}
