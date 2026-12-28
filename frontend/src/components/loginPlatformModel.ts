import * as THREE from 'three';
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';

export type PlatformDomain = 'assets' | 'monitoring' | 'automation' | 'governance';
type Material = THREE.MeshStandardMaterial;
type Point = [number, number, number];
type MaterialOptions = {
  roughness?: number;
  metalness?: number;
  emissive?: number;
  emissiveIntensity?: number;
};

const material = (color: number, options: MaterialOptions = {}) => new THREE.MeshStandardMaterial({
  color, roughness: 0.46, metalness: 0.08, ...options,
});

function box(parent: THREE.Group, size: Point, position: Point, surface: Material) {
  const radius = Math.min(0.045, Math.min(...size) * 0.16);
  const geometry = Math.min(...size) > 0.055
    ? new RoundedBoxGeometry(...size, 3, radius) : new THREE.BoxGeometry(...size);
  const mesh = new THREE.Mesh(geometry, surface);
  mesh.position.set(...position);
  mesh.castShadow = true;
  mesh.receiveShadow = size[1] <= 0.2;
  parent.add(mesh);
  return mesh;
}

function line(parent: THREE.Group, points: Point[], color: number) {
  const geometry = new THREE.BufferGeometry().setFromPoints(
    points.map((point) => new THREE.Vector3(...point)),
  );
  const route = new THREE.Line(geometry, new THREE.LineBasicMaterial({ color }));
  parent.add(route);
  return route;
}

/** Real, lit circuit traces with enough thickness to survive the fitted camera. */
function signalRoute(parent: THREE.Group, points: Point[], color: number) {
  const curve = new THREE.CatmullRomCurve3(points.map(([x, y, z]) => new THREE.Vector3(x, y, z)));
  const route = new THREE.Mesh(
    new THREE.TubeGeometry(curve, 72, 0.055, 8, false),
    material(color, { roughness: 0.3, metalness: 0.15, emissive: color, emissiveIntensity: 0.34 }),
  );
  route.castShadow = false;
  route.receiveShadow = false;
  parent.add(route);
  return route;
}

// Route around the raised hub and the foreground devices in the initial view.
const circuits: Record<PlatformDomain, Point[]> = {
  assets: [[-1.8, 0.15, -0.7], [-1.8, 0.15, -0.3], [-1.62, 0.15, -0.12], [-0.86, 0.15, -0.12]],
  monitoring: [[1.25, 0.15, -1.04], [1.09, 0.15, -1.04], [0.99, 0.15, -0.94], [0.9, 0.15, -0.45]],
  automation: [[-1.25, 0.15, 1.16], [-0.69, 0.15, 1.16], [-0.5, 0.15, 0.97], [-0.5, 0.15, 0.48]],
  governance: [[1.25, 0.15, 1.16], [0.69, 0.15, 1.16], [0.5, 0.15, 0.97], [0.5, 0.15, 0.48]],
};

export function buildPlatformModel() {
  const structure = new THREE.Group();

  // Dark layered machine deck. Saturated blue edges separate it from the ink stage.
  const hull = material(0x071524, { roughness: 0.62, metalness: 0.26 });
  const deck = material(0x0e2136, { roughness: 0.5, metalness: 0.26 });
  const deckTop = material(0x17324d, { roughness: 0.42, metalness: 0.24 });
  const rim = material(0x1d456c, { roughness: 0.38, metalness: 0.36 });
  const trim = material(0x56bdff, { roughness: 0.28, metalness: 0.22, emissive: 0x1a74d6, emissiveIntensity: 0.42 });

  // Device housings stay readable without returning to a white, overexposed board.
  const pale = material(0x1e3b5a, { roughness: 0.48, metalness: 0.22 });
  const light = material(0x86a9cc, { roughness: 0.4, metalness: 0.3 });
  const edge = material(0x3f6891, { roughness: 0.42, metalness: 0.32 });
  const screen = material(0x041526, { roughness: 0.32, metalness: 0.1 });

  // The raised blue core is the focal point between the four operation modules.
  const coreBlue = material(0x1c62ff, { roughness: 0.26, metalness: 0.22, emissive: 0x0d3b9e, emissiveIntensity: 0.28 });
  const coreTop = material(0x4b9bff, { roughness: 0.22, metalness: 0.2, emissive: 0x1f6bff, emissiveIntensity: 0.36 });
  const blue = material(0x4d8fff, { roughness: 0.3, metalness: 0.22, emissive: 0x255dda, emissiveIntensity: 0.22 });
  const teal = material(0x23c9df, { roughness: 0.3, metalness: 0.22, emissive: 0x0c7d9e, emissiveIntensity: 0.22 });
  const violet = material(0x9878ff, { roughness: 0.3, metalness: 0.22, emissive: 0x4127a8, emissiveIntensity: 0.22 });
  const rose = material(0xff70a9, { roughness: 0.3, metalness: 0.22, emissive: 0x9c2859, emissiveIntensity: 0.2 });

  box(structure, [5.86, 0.22, 4.22], [0, -0.15, 0], hull);
  box(structure, [5.8, 0.14, 4.16], [0, -0.02, 0], deck);
  box(structure, [5.56, 0.075, 3.94], [0, 0.0525, 0], deckTop);
  box(structure, [5.3, 0.028, 0.05], [0, 0.086, -1.94], trim);
  box(structure, [5.3, 0.028, 0.05], [0, 0.086, 1.94], trim);
  box(structure, [0.05, 0.028, 3.64], [-2.75, 0.086, 0], trim);
  box(structure, [0.05, 0.028, 3.64], [2.75, 0.086, 0], trim);

  box(structure, [1.9, 0.16, 1.12], [0, 0.17, 0], rim);
  box(structure, [1.66, 0.05, 1.14], [0, 0.265, 0], coreTop);
  box(structure, [1.62, 0.5, 1.06], [0, 0.52, 0], coreBlue);
  box(structure, [1.66, 0.05, 1.1], [0, 0.795, 0], coreTop);

  const definitions: { id: PlatformDomain; x: number; z: number; color: number; surface: Material }[] = [
    { id: 'assets', x: -1.8, z: -1.08, color: 0x4d8fff, surface: blue },
    { id: 'monitoring', x: 1.8, z: -1.08, color: 0x23c9df, surface: teal },
    { id: 'automation', x: -1.8, z: 1.16, color: 0x9878ff, surface: violet },
    { id: 'governance', x: 1.8, z: 1.16, color: 0xff70a9, surface: rose },
  ];
  const domains = definitions.map((definition) => {
    const group = new THREE.Group();
    const { x, z } = definition;
    group.position.set(x, 0.16, z);
    structure.add(group);
    box(group, [1.4, 0.13, 1.01], [0, 0.025, 0], pale);
    box(group, [1.28, 0.1, 0.91], [0, 0.14, 0], light);
    box(group, [0.27, 0.025, 0.045], [-0.39, 0.2, 0.36], definition.surface);
    const route = signalRoute(structure, circuits[definition.id], definition.color);
    return { ...definition, group, route };
  });

  const assets = domains[0].group;
  for (let tower = 0; tower < 3; tower += 1) {
    const x = -0.36 + tower * 0.34;
    box(assets, [0.25, 0.78, 0.48], [x, 0.59, 0], light);
    box(assets, [0.22, 0.018, 0.44], [x, 0.99, 0], blue);
    for (let row = 0; row < 3; row += 1) {
      box(assets, [0.17, 0.052, 0.012], [x, 0.35 + row * 0.16, 0.246], edge);
      box(assets, [0.032, 0.022, 0.016], [x - 0.04, 0.36 + row * 0.16, 0.255], blue);
    }
  }

  const monitoring = domains[1].group;
  box(monitoring, [0.19, 0.18, 0.17], [0, 0.29, 0], pale);
  box(monitoring, [0.96, 0.61, 0.09], [0, 0.64, -0.04], light);
  box(monitoring, [0.84, 0.46, 0.014], [0, 0.66, 0.014], screen);
  line(monitoring, [
    [-0.34, 0.58, 0.04], [-0.19, 0.58, 0.04], [-0.11, 0.75, 0.04],
    [0.02, 0.48, 0.04], [0.13, 0.67, 0.04], [0.33, 0.67, 0.04],
  ], 0x23c9df);
  box(monitoring, [0.4, 0.04, 0.3], [0, 0.21, 0.02], light);

  const automation = domains[2].group;
  for (let step = 0; step < 3; step += 1) {
    const x = -0.34 + step * 0.34;
    const y = 0.38 + step * 0.19;
    box(automation, [0.25, 0.2, 0.42], [x, y, -0.08], light);
    box(automation, [0.25, 0.025, 0.42], [x, y + 0.115, -0.08], violet);
  }
  line(automation, [
    [-0.34, 0.26, 0.22], [-0.34, 0.3, 0.22], [0, 0.3, 0.22],
    [0, 0.48, 0.22], [0.34, 0.48, 0.22], [0.34, 0.67, 0.22],
  ], 0x9878ff);

  const governance = domains[3].group;
  box(governance, [0.64, 0.7, 0.13], [0, 0.56, -0.04], light);
  box(governance, [0.66, 0.055, 0.15], [0, 0.93, -0.04], rose);
  box(governance, [0.27, 0.11, 0.03], [0, 0.92, 0.05], pale);
  for (let row = 0; row < 3; row += 1) {
    box(governance, [0.07, 0.06, 0.014], [-0.18, 0.39 + row * 0.17, 0.034], rose);
    box(governance, [0.25, 0.021, 0.014], [0.055, 0.39 + row * 0.17, 0.034], edge);
  }

  return { structure, domains };
}
