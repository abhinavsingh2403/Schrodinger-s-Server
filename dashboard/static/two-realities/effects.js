import {
  AdditiveBlending,
  AmbientLight,
  BufferAttribute,
  BufferGeometry,
  CanvasTexture,
  DirectionalLight,
  DoubleSide,
  Mesh,
  MeshBasicMaterial,
  PlaneGeometry,
  PMREMGenerator,
  PointLight,
  Points,
  PointsMaterial,
  Sprite,
  SpriteMaterial,
  SRGBColorSpace,
} from './assets/three.esm.min.js';
import { RoomEnvironment } from './assets/three.esm.min.js';

function makeSoftParticleTex(rgb) {
  const c = document.createElement('canvas');
  c.width = 64;
  c.height = 64;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(32, 32, 1, 32, 32, 30);
  g.addColorStop(0, `rgba(${rgb}, 0.95)`);
  g.addColorStop(0.45, `rgba(${rgb}, 0.35)`);
  g.addColorStop(1, `rgba(${rgb}, 0)`);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 64, 64);
  const tex = new CanvasTexture(c);
  tex.colorSpace = SRGBColorSpace;
  return tex;
}

function makeLightBeamTex() {
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 512;
  const ctx = c.getContext('2d');
  const vGrad = ctx.createLinearGradient(0, 0, 0, 512);
  vGrad.addColorStop(0, 'rgba(110, 232, 245, 0)');
  vGrad.addColorStop(0.18, 'rgba(92, 218, 240, 0.24)');
  vGrad.addColorStop(0.55, 'rgba(64, 188, 224, 0.14)');
  vGrad.addColorStop(1, 'rgba(42, 128, 178, 0)');
  ctx.fillStyle = vGrad;
  ctx.fillRect(0, 0, 256, 512);

  ctx.globalCompositeOperation = 'destination-in';
  const hGrad = ctx.createLinearGradient(0, 0, 256, 0);
  hGrad.addColorStop(0, 'rgba(255,255,255,0)');
  hGrad.addColorStop(0.5, 'rgba(255,255,255,1)');
  hGrad.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = hGrad;
  ctx.fillRect(0, 0, 256, 512);

  const tex = new CanvasTexture(c);
  tex.colorSpace = SRGBColorSpace;
  return tex;
}

function makeMistTex(rgbaInner) {
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 128;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(128, 64, 10, 128, 64, 124);
  g.addColorStop(0, rgbaInner);
  g.addColorStop(0.55, rgbaInner.replace(/[\d.]+\)$/, '0.08)'));
  g.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 256, 128);
  const tex = new CanvasTexture(c);
  tex.colorSpace = SRGBColorSpace;
  return tex;
}

function detFrac(seed) {
  const s = Math.sin(seed * 12.9898 + 78.233) * 43758.5453123;
  return s - Math.floor(s);
}

function createParticles(count, spreadX, spreadZ, maxY, tex, size, colorHex, opacity) {
  const positions = new Float32Array(count * 3);
  const seeds = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    positions[i * 3] = (detFrac(i * 3 + 1) - 0.5) * spreadX;
    positions[i * 3 + 1] = 0.25 + detFrac(i * 3 + 2) * maxY;
    positions[i * 3 + 2] = (detFrac(i * 3 + 3) - 0.5) * spreadZ;
    seeds[i] = detFrac(i * 3 + 4) * Math.PI * 2;
  }
  const geo = new BufferGeometry();
  geo.setAttribute('position', new BufferAttribute(positions, 3));
  const mat = new PointsMaterial({
    map: tex,
    color: colorHex,
    size,
    transparent: true,
    opacity,
    blending: AdditiveBlending,
    depthWrite: false,
  });
  const pts = new Points(geo, mat);
  return { pts, geo, mat, seeds, maxY };
}

/**
 * Configures balanced studio lighting, PMREM reflections, mist & particles for T1 and T2 scenes.
 */
export function createSceneEffects(renderer, sceneT1, sceneT2, options = {}) {
  const lowQuality = Boolean(options.lowQuality);
  const disposables = [];
  const track = (item) => {
    disposables.push(item);
    return item;
  };

  // Studio environment for restrained metallic reflections on T2 dark brushed aluminum
  const room = new RoomEnvironment();
  const pmrem = new PMREMGenerator(renderer);
  const envRT = track(pmrem.fromScene(room, 0.04));
  sceneT2.environment = envRT.texture;
  sceneT2.environmentIntensity = 0.28;
  room.dispose();
  pmrem.dispose();

  // T1 Lights (cool holographic sapphire)
  sceneT1.add(new AmbientLight(0x88c8ff, 0.8));
  const t1Key = new DirectionalLight(0x82c8ff, 1.7);
  t1Key.position.set(-4.5, 6.2, 4.5);
  const t1Rim = new DirectionalLight(0x4ea6ff, 1.3);
  t1Rim.position.set(4.5, 3.2, -2.5);
  sceneT1.add(t1Key, t1Rim);

  // T2 Lights (moody studio key + crisp cyan/teal rim)
  sceneT2.add(new AmbientLight(0x78a8c4, 0.24));
  const t2Key = new DirectionalLight(0xb2dcf5, 1.55);
  t2Key.position.set(4.8, 7.6, 5.2);
  t2Key.castShadow = !lowQuality;
  if (!lowQuality) {
    t2Key.shadow.mapSize.set(1024, 1024);
    t2Key.shadow.normalBias = 0.015;
    t2Key.shadow.radius = 2.6;
    t2Key.shadow.camera.near = 1;
    t2Key.shadow.camera.far = 20;
    t2Key.shadow.camera.left = -4;
    t2Key.shadow.camera.right = 4;
    t2Key.shadow.camera.top = 5;
    t2Key.shadow.camera.bottom = -3;
  }

  const t2BackRim = new DirectionalLight(0x52f2ea, 2.7);
  t2BackRim.position.set(3.2, 4.4, -4.6);

  const t2FrontFill = new DirectionalLight(0x6eb8e8, 1.65);
  t2FrontFill.position.set(-5.2, 3.2, 4.8);

  const t2TealBounce = new PointLight(0x38f2e4, 4.2, 9.5, 1.6);
  t2TealBounce.position.set(1.8, 1.75, 2.25);
  sceneT2.add(t2Key, t2BackRim, t2FrontFill, t2TealBounce);

  // Floating Atmospheric Particles
  const blueTex = track(makeSoftParticleTex('120, 198, 255'));
  const tealTex = track(makeSoftParticleTex('112, 248, 240'));
  const p1 = createParticles(lowQuality ? 28 : 54, 7.2, 7.2, 3.8, blueTex, 0.11, 0x86ccff, 0.62);
  const p2 = createParticles(lowQuality ? 42 : 84, 8.2, 8.2, 4.1, tealTex, 0.125, 0x72fff4, 0.72);
  track(p1.geo); track(p1.mat);
  track(p2.geo); track(p2.mat);
  sceneT1.add(p1.pts);
  sceneT2.add(p2.pts);

  // Subtle Upper-Right Volumetric Light Rays for T2 Hardened
  const beamTex = track(makeLightBeamTex());
  const beamGeo = track(new PlaneGeometry(2.4, 7.5));
  const beamMat = track(new MeshBasicMaterial({
    map: beamTex,
    transparent: true,
    opacity: 0.16,
    blending: AdditiveBlending,
    depthWrite: false,
    side: DoubleSide,
  }));
  const beam1 = new Mesh(beamGeo, beamMat);
  beam1.position.set(1.65, 3.25, -0.4);
  beam1.rotation.set(0.08, -0.45, -0.48);
  const beam2 = new Mesh(beamGeo, beamMat);
  beam2.position.set(2.35, 3.05, 0.65);
  beam2.rotation.set(0.05, -0.52, -0.44);
  beam2.scale.set(0.72, 0.9, 1);
  sceneT2.add(beam1, beam2);

  // Soft Ground Mist Sprites framing pedestal perimeter
  const mistT1Tex = track(makeMistTex('rgba(58, 132, 224, 0.22)'));
  const mistT2Tex = track(makeMistTex('rgba(48, 196, 212, 0.24)'));
  const mistPositions = [
    [-2.8, 0.16, 2.2, 5.2, 2.2],
    [2.6, 0.16, 2.4, 5.4, 2.3],
    [0.2, 0.14, 3.4, 6.2, 2.0],
  ];
  const mistSprites = [];
  for (const [mx, my, mz, sx, sy] of mistPositions) {
    const s1 = new Sprite(track(new SpriteMaterial({
      map: mistT1Tex,
      transparent: true,
      opacity: 0.36,
      depthWrite: false,
    })));
    s1.position.set(mx, my, mz);
    s1.scale.set(sx, sy, 1);
    sceneT1.add(s1);

    const s2 = new Sprite(track(new SpriteMaterial({
      map: mistT2Tex,
      transparent: true,
      opacity: 0.42,
      depthWrite: false,
    })));
    s2.position.set(mx, my, mz);
    s2.scale.set(sx, sy, 1);
    sceneT2.add(s2);
    mistSprites.push(s1, s2);
  }

  function animateParticles(p, dt, elapsed) {
    const arr = p.geo.attributes.position.array;
    for (let i = 0; i < p.seeds.length; i++) {
      const idx = i * 3;
      arr[idx + 1] += dt * (0.065 + (p.seeds[i] % 0.05));
      arr[idx] += Math.sin(elapsed * 0.24 + p.seeds[i]) * dt * 0.02;
      if (arr[idx + 1] > p.maxY + 0.3) arr[idx + 1] = 0.15;
    }
    p.geo.attributes.position.needsUpdate = true;
  }

  function update({ elapsed, dt, activeTier }) {
    animateParticles(p1, dt, elapsed);
    animateParticles(p2, dt, elapsed);
    const tierGlow = activeTier === 'T2' ? 1.18 : 0.94;
    t2TealBounce.intensity = (3.8 + Math.sin(elapsed * 0.85) * 0.38) * tierGlow;
    beamMat.opacity = (0.13 + Math.sin(elapsed * 0.5) * 0.018) * tierGlow;
  }

  return {
    update,
    dispose() {
      sceneT2.environment = null;
      for (const item of disposables) {
        if (item && typeof item.dispose === 'function') item.dispose();
      }
    },
  };
}
