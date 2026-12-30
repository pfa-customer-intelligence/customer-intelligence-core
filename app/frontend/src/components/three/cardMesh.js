import {
  BoxGeometry, Color, DynamicDrawUsage, ExtrudeGeometry, Group, InstancedBufferAttribute, InstancedMesh, Mesh,
  MeshPhysicalMaterial, MeshStandardMaterial, Object3D, Shape, Vector2,
} from 'three'
import { ACCENT } from './cardStyles'
import { createCardTexture } from './cardTexture'

const WIDTH = 8.56
const HEIGHT = 5.4
const DEPTH = 0.1
const COLUMNS = 64
const ROWS = 40
const RADIUS = 0.36
const TILE_X = WIDTH / COLUMNS
const TILE_Y = HEIGHT / ROWS
const CHIP_HIDDEN = 0.001

export const CARD_WIDTH = WIDTH

const fraction = value => value - Math.floor(value)
const clamp = value => Math.min(1, Math.max(0, value))

// Suite pseudo-aléatoire à graine fixe : l'effritement est identique d'un affichage à l'autre.
function seededRandom(seed) {
  let state = seed
  return () => {
    state = (state * 16807) % 2147483647
    return state / 2147483647
  }
}

// Tuiles de la carte, triées du bord droit vers la gauche : les premières se détachent d'abord.
function createTiles() {
  const random = seededRandom(7)
  const tiles = []
  for (let row = 0; row < ROWS; row += 1) {
    for (let column = 0; column < COLUMNS; column += 1) {
      const x = -WIDTH / 2 + (column + 0.5) * TILE_X
      const y = -HEIGHT / 2 + (row + 0.5) * TILE_Y
      const cornerX = Math.abs(x) - (WIDTH / 2 - RADIUS) - TILE_X / 2
      const cornerY = Math.abs(y) - (HEIGHT / 2 - RADIUS) - TILE_Y / 2
      if (cornerX > 0 && cornerY > 0 && Math.hypot(cornerX, cornerY) > RADIUS) continue
      const u = (column + 0.5) / COLUMNS
      const v = (row + 0.5) / ROWS
      const order = u + 0.06 * Math.sin(v * 9 + 1.2) + 0.035 * Math.sin(v * 21 + u * 8) + 0.1 * (v - 0.5) + (random() - 0.5) * 0.12
      tiles.push({ x, y, column, row, order, a: random(), b: random(), c: random(), d: random(), e: random(), f: random() })
    }
  }
  return tiles.sort((left, right) => right.order - left.order)
}

const TILES = createTiles()

// Chaque instance lit sa portion de la texture ; une tuile détachée vire à l'accent (attribut detached).
function patchShader(shader) {
  shader.uniforms.tileUv = { value: new Vector2(1 / COLUMNS, 1 / ROWS) }
  shader.uniforms.tileSize = { value: new Vector2(TILE_X, TILE_Y) }
  shader.uniforms.cardSize = { value: new Vector2(WIDTH, HEIGHT) }
  shader.uniforms.accent = { value: new Color(ACCENT) }
  shader.vertexShader = `attribute vec2 tileOrigin; attribute float detached; uniform vec2 tileUv; uniform vec2 tileSize;
    varying float vDetached; varying vec2 vCardUv;
    ${shader.vertexShader.replace('#include <uv_vertex>', `#include <uv_vertex>
    vMapUv = tileOrigin + uv * tileUv;
    vCardUv = tileOrigin + (position.xy / tileSize + .5) * tileUv;
    vDetached = detached;
    #ifdef USE_EMISSIVEMAP
    vEmissiveMapUv = tileOrigin + uv * tileUv;
    #endif`)}`
  shader.fragmentShader = `varying float vDetached; varying vec2 vCardUv; uniform vec3 accent; uniform vec2 cardSize;
    ${shader.fragmentShader
    .replace('#include <map_fragment>', `#include <map_fragment>
    vec2 corner = abs((vCardUv - .5) * cardSize) - (cardSize * .5 - vec2(${RADIUS}));
    if (vDetached < .001 && length(max(corner, 0.)) + min(max(corner.x, corner.y), 0.) > ${RADIUS}) discard;
    diffuseColor.rgb = mix(diffuseColor.rgb, accent, smoothstep(0., .3, vDetached));`)
    .replace('#include <emissivemap_fragment>', `#include <emissivemap_fragment>
    totalEmissiveRadiance = mix(totalEmissiveRadiance, accent * .62, smoothstep(0., .3, vDetached));`)}`
}

function createChip() {
  const width = 1.05
  const height = 0.82
  const radius = 0.13
  const outline = new Shape()
  outline.moveTo(-width / 2 + radius, -height / 2)
  outline.lineTo(width / 2 - radius, -height / 2)
  outline.quadraticCurveTo(width / 2, -height / 2, width / 2, -height / 2 + radius)
  outline.lineTo(width / 2, height / 2 - radius)
  outline.quadraticCurveTo(width / 2, height / 2, width / 2 - radius, height / 2)
  outline.lineTo(-width / 2 + radius, height / 2)
  outline.quadraticCurveTo(-width / 2, height / 2, -width / 2, height / 2 - radius)
  outline.lineTo(-width / 2, -height / 2 + radius)
  outline.quadraticCurveTo(-width / 2, -height / 2, -width / 2 + radius, -height / 2)

  const chip = new Group()
  chip.add(new Mesh(
    new ExtrudeGeometry(outline, { depth: 0.028, bevelEnabled: true, bevelSize: 0.012, bevelThickness: 0.012, bevelSegments: 3, curveSegments: 10 }),
    new MeshPhysicalMaterial({ color: 0xffd86b, metalness: 1, roughness: 0.25, envMapIntensity: 1.1 }),
  ))
  const lineMaterial = new MeshStandardMaterial({ color: 0x8a6420, metalness: 1, roughness: 0.45 })
  ;[[0, 0.14, width * 0.96, 0.014], [0, -0.14, width * 0.96, 0.014], [-0.2, 0, 0.014, height * 0.96], [0.2, 0, 0.014, height * 0.96]].forEach(([x, y, w, h]) => {
    const line = new Mesh(new BoxGeometry(w, h, 0.01), lineMaterial)
    line.position.set(x, y, 0.045)
    chip.add(line)
  })
  chip.position.set(-3.055, 0.5, DEPTH / 2)
  chip.scale.setScalar(CHIP_HIDDEN)
  return chip
}

export function createCard(index) {
  const material = new MeshPhysicalMaterial({
    metalness: 0, roughness: 0.5, clearcoat: 0.35, clearcoatRoughness: 0.3, envMapIntensity: 0.22, emissive: 0xffffff, emissiveIntensity: 0.62,
  })
  material.onBeforeCompile = patchShader
  const geometry = new BoxGeometry(TILE_X, TILE_Y, DEPTH)
  const detached = new InstancedBufferAttribute(new Float32Array(TILES.length), 1)
  detached.setUsage(DynamicDrawUsage)
  geometry.setAttribute('tileOrigin', new InstancedBufferAttribute(new Float32Array(TILES.flatMap(tile => [tile.column / COLUMNS, tile.row / ROWS])), 2))
  geometry.setAttribute('detached', detached)
  const mesh = new InstancedMesh(geometry, material, TILES.length)
  mesh.castShadow = true
  mesh.frustumCulled = false
  const chip = createChip()
  const group = new Group()
  group.add(mesh, chip)
  const placeholder = new Object3D()

  let level = 0
  let drawn = TILES.length
  let textureKey = null

  return {
    group,
    setContent(content, force = false) {
      const key = JSON.stringify([content.source, content.title, content.line1, content.line2])
      if (key === textureKey && !force) return
      textureKey = key
      material.map?.dispose()
      material.map = createCardTexture(content)
      material.emissiveMap = material.map
      material.needsUpdate = true
    },
    // assembly : 0 (tuiles dispersées) à 1 (carte montée). target : part de tuiles détachées.
    animate({ target, assembly, settling, time, delta, still, ease }) {
      level += (target - level) * (still ? 1 : 1 - Math.exp(-delta * 2.2))
      if (Math.abs(target - level) < 0.0005) level = target
      const cut = level * TILES.length
      const count = assembly < 1 || settling ? TILES.length : Math.min(TILES.length, Math.max(drawn, Math.ceil(cut) + 1))
      for (let n = 0; n < count; n += 1) {
        const tile = TILES[n]
        const progress = cut > 0 ? Math.max(0, 1 - n / cut) : 0
        let { x, y } = tile
        let z = 0
        let rx = 0
        let ry = 0
        let rz = 0
        let scale = 1
        let tint = 0
        if (progress > 0) {
          const drift = progress ** 1.7
          x += drift * (1.5 + 3.3 * tile.a)
          y += drift * ((tile.b - 0.5) * 2.7 + 0.15) + drift * 0.14 * Math.sin(time * 0.8 + tile.d * 6.28)
          z = drift * (tile.c - 0.4) * 3.8
          rx = drift * ((tile.d - 0.5) * 7 + time * 0.5 * (tile.e - 0.5))
          ry = drift * ((tile.e - 0.5) * 7 + time * 0.4 * (tile.f - 0.5))
          rz = drift * (tile.f - 0.5) * 6
          scale = 1 - 0.4 * drift * tile.f
          tint = Math.min(1, progress * 3)
        }
        if (assembly < 1) {
          const local = clamp(assembly * 1.5 - (n / TILES.length) * 0.5)
          const placed = local * local * (3 - 2 * local)
          const loose = 1 - placed
          const angle = fraction(tile.a + index * 0.37) * 6.283 + time * 0.3 * (0.5 + tile.b)
          const radius = 4 + 7 * fraction(tile.b + index * 0.21)
          x = x * placed + Math.cos(angle) * radius * 1.5 * loose
          y = y * placed + (fraction(tile.c + index * 0.53) - 0.5) * 11 * loose
          z = z * placed + (Math.sin(angle) * radius * 0.7 - 1) * loose
          rx += loose * (tile.d * 9 + time)
          ry += loose * (tile.e * 9 + time * 0.7)
          rz += loose * tile.f * 6
          if (tile.e < 0.3) tint = Math.max(tint, Math.min(1, loose * 2.2))
        }
        placeholder.position.set(x, y, z)
        placeholder.rotation.set(rx, ry, rz)
        placeholder.scale.setScalar(scale)
        placeholder.updateMatrix()
        mesh.setMatrixAt(n, placeholder.matrix)
        detached.array[n] = tint
      }
      drawn = Math.ceil(cut) + 1
      mesh.instanceMatrix.needsUpdate = true
      detached.needsUpdate = true
      const chipScale = assembly > 0.75 ? 1 : CHIP_HIDDEN
      chip.scale.setScalar(chip.scale.x + (chipScale - chip.scale.x) * ease)
    },
    dispose() {
      material.map?.dispose()
      mesh.dispose()
      group.traverse(child => { child.geometry?.dispose(); child.material?.dispose() })
    },
  }
}
