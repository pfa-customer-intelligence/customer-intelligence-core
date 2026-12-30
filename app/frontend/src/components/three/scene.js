import {
  BackSide, BoxGeometry, Color, DirectionalLight, DoubleSide, Mesh, MeshBasicMaterial, NoToneMapping, PCFSoftShadowMap,
  PerspectiveCamera, PlaneGeometry, PMREMGenerator, Scene, ShadowMaterial, WebGLRenderer,
} from 'three'
import { CARD_WIDTH, createCard } from './cardMesh'
import { CARD_FONTS } from './cardTexture'

const FIELD_OF_VIEW = 24
const VIEW_RATIO = 2 * Math.tan((FIELD_OF_VIEW / 2) * Math.PI / 180)
const NARROW_LAYOUT = '(max-width: 1180px)'
const REDUCED_MOTION = '(prefers-reduced-motion: reduce)'
const STILL_FRAMES = 4

// Studio lumineux reflété par les cartes et la puce.
function createEnvironment(renderer) {
  const studio = new Scene()
  studio.add(new Mesh(new BoxGeometry(40, 24, 40), new MeshBasicMaterial({ color: new Color(0.62, 0.64, 0.7), side: BackSide })))
  ;[
    [0, 11.9, 0, 18, 18, Math.PI / 2, 0, 10], [-19.9, 2, 6, 10, 14, 0, Math.PI / 2, 7], [19.9, 3, -4, 5, 16, 0, Math.PI / 2, 5],
    [-6, 4, 19.9, 7, 12, 0, 0, 7], [9, -2, 19.9, 3, 14, 0, 0, 3],
  ].forEach(([x, y, z, width, height, rx, ry, intensity]) => {
    const panel = new Mesh(new PlaneGeometry(width, height), new MeshBasicMaterial({ color: new Color(intensity, intensity, intensity), side: DoubleSide }))
    panel.position.set(x, y, z)
    panel.rotation.set(rx, ry, 0)
    studio.add(panel)
  })
  const generator = new PMREMGenerator(renderer)
  const target = generator.fromScene(studio, 0.04)
  generator.dispose()
  studio.traverse(child => { child.geometry?.dispose(); child.material?.dispose() })
  return target
}

function createSun() {
  const sun = new DirectionalLight(0xffffff, 1.5)
  sun.position.set(-5, 12, 10)
  sun.castShadow = true
  sun.shadow.mapSize.set(2048, 2048)
  sun.shadow.radius = 9
  sun.shadow.bias = -0.0005
  Object.assign(sun.shadow.camera, { left: -15, bottom: -15, right: 15, top: 15, far: 60 })
  return sun
}

// Présentation de l'intro : éventail sur écran large, pile sur écran étroit.
function introPose(index, count, wide) {
  const middle = (count - 1) / 2
  const offset = index - middle
  const side = middle ? -offset / middle : 0
  const crowded = count > 3
  if (!wide) return { position: [0, -offset * (crowded ? 2.95 : 3.6), 0], rotation: [-0.05, side * 0.3, side * 0.05], scale: crowded ? 0.52 : 0.62 }
  // À quatre cartes, chacune passe devant la précédente : le nom, à gauche, reste toujours lisible.
  if (crowded) return { position: [offset * 4, side * 0.2, offset * 1.1 - 0.6], rotation: [-0.05, side * 0.2, side * 0.06], scale: 0.76 }
  return { position: [offset * 5, side * 0.2, -Math.abs(offset) * 1.4], rotation: [-0.05, side * 0.34, side * 0.06], scale: 0.8 }
}

// Carte active au premier plan, les autres décalées derrière elle.
function stackPose(rank, count) {
  if (rank === 0) return { position: [0, 0, 0], rotation: [-0.07, -0.36, 0.045], scale: 1 }
  const tight = count > 3 ? 0.7 : 1
  return { position: [rank * 1.4 * tight, rank * 0.95 * tight, -rank * 3.6 * tight], rotation: [-0.07, -0.36, 0.045 + rank * 0.045 * tight], scale: 0.84 }
}

/**
 * Monte la scène dans `host`. `mode` : `intro`, `portfolio` ou `client`.
 * `cards` : [{ source, title, line1, line2, erosion }], `erosion` entre 0 et 1.
 */
export function createCardScene({ host, mode, cards, active, onLost }) {
  const canvas = document.createElement('canvas')
  const renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true })
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = PCFSoftShadowMap
  renderer.toneMapping = NoToneMapping
  host.appendChild(canvas)

  const intro = mode === 'intro'
  const scene = new Scene()
  const camera = new PerspectiveCamera(FIELD_OF_VIEW, 1.6, 1, 700)
  const environment = createEnvironment(renderer)
  scene.environment = environment.texture
  const sun = createSun()
  const floor = new Mesh(new PlaneGeometry(120, 70), new ShadowMaterial({ color: 0x312e87, opacity: 0.14 }))
  floor.rotation.x = -Math.PI / 2
  floor.position.y = -3.55
  floor.receiveShadow = true
  scene.add(sun, floor)

  let content = cards
  let activeIndex = active
  const meshes = cards.map((card, index) => {
    const mesh = createCard(index)
    mesh.setContent(card)
    const start = introPose(index, cards.length, true)
    mesh.group.position.set(start.position[0], 0, -3)
    mesh.group.scale.setScalar(0.8)
    scene.add(mesh.group)
    return mesh
  })

  const reducedMotion = window.matchMedia(REDUCED_MOTION)
  const narrowLayout = window.matchMedia(NARROW_LAYOUT)
  const pointer = { x: 0, y: 0 }
  const view = { x: 0, y: -0.035, distance: 33 }
  let size = { width: 0, height: 0 }
  let assembly = 0
  let delay = 0.35
  let settling = 2
  let time = 0
  let last = performance.now()
  let frame = 0
  let pending = STILL_FRAMES
  let visible = true
  let disposed = false

  function cameraTarget() {
    const { width, height } = size
    const fit = Math.max(1, 1.6 * height / width)
    if (intro) return { x: 0, y: -0.03, distance: width > 820 ? 33 * fit : 50 }
    if (narrowLayout.matches) return { x: 0.06, y: -0.05, distance: height / (VIEW_RATIO * Math.min(0.64 * width, 500) / CARD_WIDTH) }
    if (mode === 'client') return { x: -0.16, y: -0.03, distance: 25 * fit }
    return { x: -0.14, y: 0.04, distance: 29 * fit }
  }

  function placeCard(mesh, index, ease, still) {
    const { group } = mesh
    const pose = intro ? introPose(index, meshes.length, size.width > 820) : stackPose((index - activeIndex + meshes.length) % meshes.length, meshes.length)
    const tilt = intro ? 0.5 : 1
    const [px, py, pz] = pose.position
    const [rx, ry, rz] = pose.rotation
    group.position.x += (px - group.position.x) * ease
    group.position.y += (py + (still ? 0 : 0.08 * Math.sin(time * 0.7 + index * 1.7)) - group.position.y) * ease
    group.position.z += (pz - group.position.z) * ease
    group.rotation.x += (rx + pointer.y * 0.12 * tilt - group.rotation.x) * ease
    group.rotation.y += (ry + pointer.x * 0.2 * tilt + (still ? 0 : 0.04 * Math.sin(time * 0.5 + index)) - group.rotation.y) * ease
    group.rotation.z += (rz - group.rotation.z) * ease
    group.scale.setScalar(group.scale.x + (pose.scale - group.scale.x) * ease)
  }

  function draw(now) {
    const still = reducedMotion.matches
    // L'horodatage de l'image peut précéder la création de la scène : jamais de pas négatif.
    const elapsed = Math.max(0, (now - last) / 1000)
    const delta = Math.min(0.05, elapsed)
    // L'assemblage suit le temps réel : il ne s'éternise pas sur une machine lente.
    const assemblyDelta = Math.min(0.25, elapsed)
    last = now
    if (still) {
      assembly = 1
      pointer.x = 0
      pointer.y = 0
    } else {
      time += delta
      if (assembly < 1) {
        if (delay > 0) delay -= assemblyDelta
        else assembly = Math.min(1, assembly + assemblyDelta / (intro ? 3.2 : 1.3))
      }
    }
    const ease = still ? 1 : 1 - Math.exp(-delta * 3.2)
    meshes.forEach((mesh, index) => {
      const target = !intro && index === activeIndex ? content[index].erosion || 0 : 0
      mesh.animate({ target, assembly, settling: settling > 0, time, delta, still, ease })
      placeCard(mesh, index, ease, still)
    })
    if (assembly >= 1 && settling > 0) settling -= 1

    const target = cameraTarget()
    view.x += (target.x - view.x) * ease
    view.y += (target.y - view.y) * ease
    view.distance += (target.distance - view.distance) * ease
    camera.position.set(0, 0.5, view.distance)
    camera.lookAt(0, -0.2, 0)
    camera.setViewOffset(size.width, size.height, view.x * size.width, view.y * size.height, size.width, size.height)
    renderer.render(scene, camera)
  }

  function tick(now) {
    frame = 0
    if (disposed || !visible) return
    if (size.width && size.height) draw(now)
    pending -= 1
    if (!reducedMotion.matches || pending > 0) frame = requestAnimationFrame(tick)
  }

  // Mouvement réduit : quelques images suffisent après un changement, puis la boucle s'arrête.
  function wake() {
    pending = STILL_FRAMES
    if (!frame && visible && !disposed) {
      last = performance.now()
      frame = requestAnimationFrame(tick)
    }
  }

  function resize() {
    const width = host.clientWidth
    const height = host.clientHeight
    if (!width || !height) return
    size = { width, height }
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1))
    renderer.setSize(width, height, false)
    camera.aspect = width / height
    if (settling === 2 && assembly === 0) Object.assign(view, cameraTarget())
    wake()
  }

  function onPointerMove(event) {
    if (reducedMotion.matches) return
    const box = host.getBoundingClientRect()
    pointer.x = Math.min(1, Math.max(-1, (event.clientX - box.left) / box.width * 2 - 1))
    pointer.y = Math.min(1, Math.max(-1, (event.clientY - box.top) / box.height * 2 - 1))
  }

  function onContextLost(event) {
    event.preventDefault()
    onLost()
  }

  const resizeObserver = new ResizeObserver(resize)
  resizeObserver.observe(host)
  const visibilityObserver = new IntersectionObserver(entries => {
    visible = entries[entries.length - 1].isIntersecting
    if (visible) wake()
  })
  visibilityObserver.observe(host)
  window.addEventListener('pointermove', onPointerMove)
  reducedMotion.addEventListener('change', wake)
  canvas.addEventListener('webglcontextlost', onContextLost)
  resize()

  if (document.fonts?.load) {
    Promise.all(CARD_FONTS.map(font => document.fonts.load(font))).then(() => {
      if (disposed) return
      meshes.forEach((mesh, index) => mesh.setContent(content[index], true))
      wake()
    }, () => {})
  }

  return {
    update({ cards: nextCards, active: nextActive }) {
      content = nextCards
      activeIndex = nextActive
      meshes.forEach((mesh, index) => mesh.setContent(content[index]))
      wake()
    },
    dispose() {
      disposed = true
      cancelAnimationFrame(frame)
      resizeObserver.disconnect()
      visibilityObserver.disconnect()
      window.removeEventListener('pointermove', onPointerMove)
      reducedMotion.removeEventListener('change', wake)
      canvas.removeEventListener('webglcontextlost', onContextLost)
      meshes.forEach(mesh => mesh.dispose())
      floor.geometry.dispose()
      floor.material.dispose()
      sun.dispose()
      environment.dispose()
      renderer.dispose()
      renderer.forceContextLoss()
      canvas.remove()
    },
  }
}
