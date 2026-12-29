import {
  AdditiveBlending,
  BoxGeometry,
  BufferAttribute,
  BufferGeometry,
  CanvasTexture,
  CatmullRomCurve3,
  Color,
  CylinderGeometry,
  DoubleSide,
  EdgesGeometry,
  ExtrudeGeometry,
  Group,
  InstancedMesh,
  LineBasicMaterial,
  LineSegments,
  Matrix4,
  Mesh,
  MeshBasicMaterial,
  MeshPhysicalMaterial,
  MeshStandardMaterial,
  PlaneGeometry,
  RingGeometry,
  RoundedBoxGeometry,
  ShaderMaterial,
  Shape,
  Sprite,
  SpriteMaterial,
  SRGBColorSpace,
  TubeGeometry,
  Vector3,
} from './assets/three.esm.min.js';

/**
 * Conceptual HoneyFS visualization nodes (educational representation only; never exposes real server files).
 */
export const FILESYSTEM_NODES = [
  {
    id: 'etc_passwd',
    path: '/etc/passwd',
    kind: 'folder',
    tier: 'T1 & T2',
    side: 'shared',
    pos: [-3.05, 1.38, 1.65],
    desc: 'Base identity entries present inside the memory-backed HoneyFS.'
  },
  {
    id: 'home_volatile',
    path: '/home/session',
    kind: 'folder',
    tier: 'T1 & T2',
    side: 'shared',
    pos: [-2.42, 1.98, -0.58],
    desc: 'Volatile per-session working directory under memory-backed emulation.'
  },
  {
    id: 'bin_stubs',
    path: '/bin (T1 stubs)',
    kind: 'folder',
    tier: 'T1 & T2',
    side: 'shared',
    pos: [-2.68, 1.02, 2.22],
    desc: 'Minimal baseline command surface available prior to escalation.'
  },
  {
    id: 'opt_deploy',
    path: '/opt/deploy/config.env',
    kind: 'document',
    tier: 'T2 Hardened',
    side: 't2',
    pos: [2.32, 1.18, 2.28],
    desc: 'Staged HoneyFS environment file visible once the session transitions to T2 Hardened.'
  },
  {
    id: 'var_log_auth',
    path: '/var/log/auth.log',
    kind: 'document',
    tier: 'T2 Hardened',
    side: 't2',
    pos: [2.78, 1.88, 0.88],
    desc: 'Richer system & authentication log simulation inside expanded command emulation.'
  },
  {
    id: 'usr_local_bin',
    path: '/usr/local/bin',
    kind: 'folder',
    tier: 'T2 Hardened',
    side: 't2',
    pos: [3.48, 1.52, -0.35],
    desc: 'Additional emulated administrative utilities activated in T2 Hardened.'
  },
  {
    id: 'root_ssh',
    path: '/root/.ssh/keys',
    kind: 'document',
    tier: 'T2 Hardened',
    side: 't2',
    pos: [1.96, 2.18, -1.52],
    desc: 'Expanded SSH key and host trust artifacts modeled in T2 HoneyFS.'
  },
  {
    id: 'etc_systemd',
    path: '/etc/systemd/units',
    kind: 'folder',
    tier: 'T2 Hardened',
    side: 't2',
    pos: [3.34, 2.34, 1.62],
    desc: 'Simulated service hierarchy maintaining consistency during multi-step inspection.'
  },
  {
    id: 'var_spool',
    path: '/var/spool/cron',
    kind: 'folder',
    tier: 'T2 Hardened',
    side: 't2',
    pos: [1.38, 0.86, 2.92],
    desc: 'Extended daemon and scheduler directory structure unlocked by T2 persona.'
  }
];

function makeGlowTexture(innerRgba, midRgba) {
  const c = document.createElement('canvas');
  c.width = 128;
  c.height = 128;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(64, 64, 2, 64, 64, 64);
  g.addColorStop(0, innerRgba);
  g.addColorStop(0.35, midRgba);
  g.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 128, 128);
  const tex = new CanvasTexture(c);
  tex.colorSpace = SRGBColorSpace;
  return tex;
}

function makePerforatedGrilleTexture() {
  const c = document.createElement('canvas');
  c.width = 512;
  c.height = 96;
  const ctx = c.getContext('2d');
  const bg = ctx.createLinearGradient(0, 0, 0, 96);
  bg.addColorStop(0, '#364b5f');
  bg.addColorStop(0.4, '#1b2836');
  bg.addColorStop(1, '#0d151e');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, 512, 96);

  ctx.fillStyle = '#04080d';
  for (let row = 0; row < 5; row++) {
    for (let col = 0; col < 34; col++) {
      const cx = 14 + col * 14.5 + (row % 2) * 7;
      const cy = 12 + row * 17;
      ctx.beginPath();
      ctx.arc(cx, cy, 4.6, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  const tex = new CanvasTexture(c);
  tex.colorSpace = SRGBColorSpace;
  return tex;
}

function makePcbFloorTexture(isT2) {
  const c = document.createElement('canvas');
  c.width = 1024;
  c.height = 1024;
  const ctx = c.getContext('2d');
  ctx.clearRect(0, 0, 1024, 1024);

  const radial = ctx.createRadialGradient(512, 512, 90, 512, 512, 500);
  if (isT2) {
    radial.addColorStop(0, 'rgba(10, 28, 40, 0.92)');
    radial.addColorStop(0.55, 'rgba(6, 17, 26, 0.72)');
    radial.addColorStop(0.86, 'rgba(4, 10, 16, 0.24)');
    radial.addColorStop(1, 'rgba(4, 8, 14, 0)');
  } else {
    radial.addColorStop(0, 'rgba(10, 26, 52, 0.44)');
    radial.addColorStop(0.55, 'rgba(8, 22, 46, 0.24)');
    radial.addColorStop(0.86, 'rgba(6, 16, 36, 0.08)');
    radial.addColorStop(1, 'rgba(4, 8, 14, 0)');
  }
  ctx.fillStyle = radial;
  ctx.fillRect(0, 0, 1024, 1024);

  // Fine PCB grid lines fading near the perimeter
  ctx.strokeStyle = isT2 ? 'rgba(62, 206, 224, 0.14)' : 'rgba(86, 172, 255, 0.14)';
  ctx.lineWidth = 1;
  const step = 32;
  for (let i = 0; i <= 1024; i += step) {
    ctx.beginPath();
    ctx.moveTo(i, 64);
    ctx.lineTo(i, 960);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(64, i);
    ctx.lineTo(960, i);
    ctx.stroke();
  }

  // Soft edge mask using destination-in radial
  ctx.globalCompositeOperation = 'destination-in';
  const mask = ctx.createRadialGradient(512, 512, 160, 512, 512, 498);
  mask.addColorStop(0, 'rgba(255,255,255,1)');
  mask.addColorStop(0.68, 'rgba(255,255,255,0.85)');
  mask.addColorStop(1, 'rgba(255,255,255,0)');
  ctx.fillStyle = mask;
  ctx.fillRect(0, 0, 1024, 1024);

  const tex = new CanvasTexture(c);
  tex.colorSpace = SRGBColorSpace;
  return tex;
}

function makeDocLinesTexture(color) {
  const c = document.createElement('canvas');
  c.width = 128;
  c.height = 160;
  const ctx = c.getContext('2d');
  ctx.clearRect(0, 0, 128, 160);
  ctx.fillStyle = color;
  const widths = [64, 84, 72, 88, 56, 78];
  widths.forEach((w, idx) => {
    ctx.globalAlpha = idx === 0 ? 0.95 : 0.68;
    ctx.fillRect(20, 42 + idx * 17, w, 5);
  });
  const tex = new CanvasTexture(c);
  tex.colorSpace = SRGBColorSpace;
  return tex;
}

function createFolderGeometry() {
  const s = new Shape();
  const w = 0.24;
  const h = 0.175;
  s.moveTo(-w, -h);
  s.lineTo(w, -h);
  s.lineTo(w, h * 0.66);
  s.lineTo(-w * 0.05, h * 0.66);
  s.lineTo(-w * 0.2, h);
  s.lineTo(-w, h);
  s.closePath();
  const geo = new ExtrudeGeometry(s, {
    depth: 0.045,
    bevelEnabled: true,
    bevelThickness: 0.01,
    bevelSize: 0.01,
    bevelSegments: 2,
  });
  geo.center();
  return geo;
}

function createDocumentGeometry() {
  const s = new Shape();
  const w = 0.155;
  const h = 0.21;
  const fold = 0.085;
  s.moveTo(-w, -h);
  s.lineTo(w, -h);
  s.lineTo(w, h - fold);
  s.lineTo(w - fold, h);
  s.lineTo(-w, h);
  s.closePath();
  const geo = new ExtrudeGeometry(s, {
    depth: 0.028,
    bevelEnabled: true,
    bevelThickness: 0.008,
    bevelSize: 0.008,
    bevelSegments: 2,
  });
  geo.center();
  return geo;
}

function makeHoloShaderMaterial(colorHex, scanSpeed) {
  return new ShaderMaterial({
    uniforms: {
      uTime: { value: 0 },
      uColor: { value: new Color(colorHex) },
      uScanSpeed: { value: scanSpeed },
      uIntensity: { value: 1.0 },
    },
    vertexShader: `
      varying vec3 vNormalWorld;
      varying vec3 vWorldPos;
      varying vec3 vViewDir;
      void main() {
        vec4 worldPos = modelMatrix * vec4(position, 1.0);
        vWorldPos = worldPos.xyz;
        vNormalWorld = normalize(mat3(modelMatrix) * normal);
        vViewDir = normalize(cameraPosition - worldPos.xyz);
        gl_Position = projectionMatrix * viewMatrix * worldPos;
      }
    `,
    fragmentShader: `
      uniform float uTime;
      uniform vec3 uColor;
      uniform float uScanSpeed;
      uniform float uIntensity;
      varying vec3 vNormalWorld;
      varying vec3 vWorldPos;
      varying vec3 vViewDir;
      void main() {
        float fresnel = pow(1.0 - abs(dot(normalize(vNormalWorld), normalize(vViewDir))), 2.1);
        float scan = 0.5 + 0.5 * sin(vWorldPos.y * 26.0 - uTime * uScanSpeed);
        float sweep = smoothstep(0.92, 1.0, sin(vWorldPos.y * 1.4 - uTime * 0.95));
        float alpha = (0.065 + fresnel * 0.34 + scan * 0.045 + sweep * 0.14) * uIntensity;
        vec3 col = uColor * (0.85 + fresnel * 0.8 + sweep * 0.55);
        gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.65));
      }
    `,
    transparent: true,
    depthWrite: false,
    blending: AdditiveBlending,
    side: DoubleSide,
  });
}

/**
 * Builds synchronized T1 Lite & T2 Hardened server assemblies sharing exact geometry coordinates.
 */
export function createDualServerSystem(options = {}) {
  const lowQuality = Boolean(options.lowQuality);
  const disposables = [];
  const track = (obj) => {
    disposables.push(obj);
    return obj;
  };

  const t1Root = new Group();
  const t2Root = new Group();

  // Shared Geometries
  const boxGeo = track(new BoxGeometry(1, 1, 1));
  const chassisGeo = track(new RoundedBoxGeometry(1.66, 3.06, 1.66, 3, 0.045));
  const chassisEdges = track(new EdgesGeometry(chassisGeo, 18));
  const topCrownGeo = track(new RoundedBoxGeometry(1.58, 0.09, 1.58, 2, 0.025));
  const topCrownEdges = track(new EdgesGeometry(topCrownGeo, 20));
  const step1Geo = track(new RoundedBoxGeometry(4.78, 0.22, 4.78, 3, 0.06));
  const step1Edges = track(new EdgesGeometry(step1Geo, 24));
  const step2Geo = track(new RoundedBoxGeometry(3.64, 0.15, 3.64, 2, 0.04));
  const step2Edges = track(new EdgesGeometry(step2Geo, 24));
  const step3Geo = track(new RoundedBoxGeometry(2.44, 0.16, 2.44, 2, 0.035));
  const step3Edges = track(new EdgesGeometry(step3Geo, 24));
  const cornerGeo = track(new RoundedBoxGeometry(0.68, 0.28, 0.68, 2, 0.03));
  const cornerEdges = track(new EdgesGeometry(cornerGeo, 24));
  const bladeGeo = track(new RoundedBoxGeometry(1.32, 0.265, 0.07, 2, 0.015));
  const bladeEdges = track(new EdgesGeometry(bladeGeo, 22));
  const shelfGeo = track(new BoxGeometry(1.42, 0.025, 1.38));
  const shelfEdges = track(new EdgesGeometry(shelfGeo));
  const floorPlaneGeo = track(new PlaneGeometry(9.6, 9.6));
  const innerBayPlaneGeo = track(new PlaneGeometry(1.38, 2.74));
  const grilleGeo = track(new PlaneGeometry(0.76, 0.18));
  const folderGeo = track(createFolderGeometry());
  const folderEdges = track(new EdgesGeometry(folderGeo, 28));
  const docGeo = track(createDocumentGeometry());
  const docEdges = track(new EdgesGeometry(docGeo, 28));
  const docLinesGeo = track(new PlaneGeometry(0.24, 0.30));

  // Shared Textures
  const t1FloorTex = track(makePcbFloorTexture(false));
  const t2FloorTex = track(makePcbFloorTexture(true));
  const grilleTex = track(makePerforatedGrilleTexture());
  const glowBlueTex = track(makeGlowTexture('rgba(130, 212, 255, 0.95)', 'rgba(62, 166, 255, 0.32)'));
  const glowTealTex = track(makeGlowTexture('rgba(128, 255, 242, 0.95)', 'rgba(42, 214, 210, 0.34)'));
  const docTexT2 = track(makeDocLinesTexture('#8ef7ef'));

  // Materials: T1 Lite Holographic
  const t1HoloShell = track(makeHoloShaderMaterial(0x4ca4ff, 3.0));
  const t1HoloBlade = track(makeHoloShaderMaterial(0x5ebaff, 4.0));
  const t1LinePrimary = track(new LineBasicMaterial({ color: 0x6ec3ff, transparent: true, opacity: 0.94 }));
  const t1LineSecondary = track(new LineBasicMaterial({ color: 0x3b8ce8, transparent: true, opacity: 0.42 }));
  const t1FloorMat = track(new MeshBasicMaterial({
    map: t1FloorTex,
    transparent: true,
    opacity: 0.86,
    depthWrite: false,
  }));
  const t1PedestalGlass = track(new MeshStandardMaterial({
    color: 0x061428,
    emissive: 0x103866,
    emissiveIntensity: 0.35,
    roughness: 0.38,
    metalness: 0.3,
    transparent: true,
    opacity: 0.16,
  }));
  const t1LedMat = track(new MeshBasicMaterial({
    color: 0x6ec6ff,
    transparent: true,
    opacity: 0.65,
  }));

  // Materials: T2 Hardened Dark Anodized Metal + Saturated Cyan/Teal LEDs
  const t2DarkMetal = track(new MeshPhysicalMaterial({
    color: 0x091018,
    metalness: 0.72,
    roughness: 0.44,
    clearcoat: 0.22,
    clearcoatRoughness: 0.34,
  }));
  const t2SteelRim = track(new MeshPhysicalMaterial({
    color: 0x162230,
    metalness: 0.78,
    roughness: 0.40,
    clearcoat: 0.24,
    clearcoatRoughness: 0.32,
  }));
  const t2Cavity = track(new MeshStandardMaterial({
    color: 0x03060a,
    metalness: 0.40,
    roughness: 0.88,
  }));
  const t2PedestalDark = track(new MeshPhysicalMaterial({
    color: 0x060a10,
    metalness: 0.65,
    roughness: 0.52,
    clearcoat: 0.14,
    clearcoatRoughness: 0.4,
  }));
  const t2EdgeTrim = track(new LineBasicMaterial({ color: 0x3b6f8c, transparent: true, opacity: 0.32 }));
  const t2TealEmissive = track(new MeshStandardMaterial({
    color: 0x1ef2e0,
    emissive: 0x0cd8c8,
    emissiveIntensity: 2.2,
    roughness: 0.22,
    metalness: 0.08,
  }));
  const t2CyanBeamMat = track(new MeshStandardMaterial({
    color: 0x38d8f0,
    emissive: 0x169ec0,
    emissiveIntensity: 1.4,
    roughness: 0.28,
  }));
  const t2FloorMat = track(new MeshBasicMaterial({
    map: t2FloorTex,
    transparent: true,
    opacity: 0.96,
    depthWrite: false,
  }));
  const t2GrilleMat = track(new MeshStandardMaterial({
    map: grilleTex,
    metalness: 0.72,
    roughness: 0.38,
  }));

  // Build identical structural tower + pedestal into scene root
  function buildSharedHardware(root, isT2) {
    // PCB ground plane
    const floor = new Mesh(floorPlaneGeo, isT2 ? t2FloorMat : t1FloorMat);
    floor.rotation.x = -Math.PI / 2;
    floor.position.y = -0.01;
    floor.receiveShadow = isT2;
    root.add(floor);

    // Step 1: Outer motherboard slab
    const s1 = new Mesh(step1Geo, isT2 ? t2PedestalDark : t1PedestalGlass);
    s1.position.y = 0.09;
    s1.receiveShadow = isT2;
    root.add(s1);
    root.add(positionObj(new LineSegments(step1Edges, isT2 ? t2EdgeTrim : t1LinePrimary), 0, 0.09, 0));

    // Step 2: Mid hardware platform
    const s2 = new Mesh(step2Geo, isT2 ? t2DarkMetal : t1PedestalGlass);
    s2.position.y = 0.24;
    s2.receiveShadow = isT2;
    root.add(s2);
    root.add(positionObj(new LineSegments(step2Edges, isT2 ? t2EdgeTrim : t1LinePrimary), 0, 0.24, 0));

    // Under-step glowing perimeter rail
    const rail2 = new Mesh(boxGeo, isT2 ? t2CyanBeamMat : t1LedMat);
    rail2.scale.set(3.67, 0.018, 3.67);
    rail2.position.y = 0.195;
    root.add(rail2);

    // Step 3: Tower collar plinth
    const s3 = new Mesh(step3Geo, isT2 ? t2SteelRim : t1PedestalGlass);
    s3.position.y = 0.36;
    s3.receiveShadow = isT2;
    root.add(s3);
    root.add(positionObj(new LineSegments(step3Edges, isT2 ? t2EdgeTrim : t1LinePrimary), 0, 0.36, 0));

    // 4 Corner mounting brackets on Step 1
    for (const sx of [-1, 1]) {
      for (const sz of [-1, 1]) {
        const cx = sx * 2.16;
        const cz = sz * 2.16;
        const clamp = new Mesh(cornerGeo, isT2 ? t2SteelRim : t1PedestalGlass);
        clamp.position.set(cx, 0.13, cz);
        root.add(clamp);
        root.add(positionObj(new LineSegments(cornerEdges, isT2 ? t2EdgeTrim : t1LinePrimary), cx, 0.13, cz));
      }
    }

    // 4 vertical glowing pedestal vent bars (bottom-left & bottom-right front bevel aesthetic)
    const slitMat = isT2 ? t2TealEmissive : t1LedMat;
    const slitInst = new InstancedMesh(boxGeo, slitMat, 8);
    const m = new Matrix4();
    for (let i = 0; i < 4; i++) {
      // Front-left bevel corner
      m.makeScale(0.055, 0.11, 0.025).setPosition(-1.72 + i * 0.115, 0.13, 2.39);
      slitInst.setMatrixAt(i, m);
      // Front-right corner
      m.makeScale(0.055, 0.11, 0.025).setPosition(1.34 + i * 0.115, 0.13, 2.39);
      slitInst.setMatrixAt(4 + i, m);
    }
    slitInst.instanceMatrix.needsUpdate = true;
    root.add(slitInst);

    // Central Server Tower Housing (centered at y = 1.97, spanning y = 0.44 .. 3.50)
    const towerY = 1.97;
    const body = new Mesh(chassisGeo, isT2 ? t2DarkMetal : t1HoloShell);
    body.position.y = towerY;
    body.castShadow = isT2;
    body.receiveShadow = isT2;
    root.add(body);
    root.add(positionObj(new LineSegments(chassisEdges, isT2 ? t2EdgeTrim : t1LinePrimary), 0, towerY, 0));

    // Top chamfer crown + hollow glowing perimeter trim frame (keeps top metallic roof dark)
    const crown = new Mesh(topCrownGeo, isT2 ? t2DarkMetal : t1HoloShell);
    crown.position.y = 3.52;
    root.add(crown);
    root.add(positionObj(new LineSegments(topCrownEdges, isT2 ? t2EdgeTrim : t1LinePrimary), 0, 3.52, 0));

    const topRimMat = isT2 ? t2CyanBeamMat : t1LinePrimary;
    const topRingBox = track(new BoxGeometry(1.48, 0.014, 1.48));
    const topRing = track(new EdgesGeometry(topRingBox));
    const topRingLineMat = isT2 ? track(new LineBasicMaterial({ color: 0x6ce8ff, transparent: true, opacity: 0.72 })) : t1LinePrimary;
    root.add(positionObj(new LineSegments(topRing, topRingLineMat), 0, 3.57, 0));
    if (isT2) {
      for (const [rx, rz, rw, rd] of [
        [0, 0.74, 1.48, 0.022],
        [0, -0.74, 1.48, 0.022],
        [-0.74, 0, 0.022, 1.48],
        [0.74, 0, 0.022, 1.48],
      ]) {
        const edgeBar = new Mesh(boxGeo, topRimMat);
        edgeBar.scale.set(rw, 0.016, rd);
        edgeBar.position.set(rx, 3.57, rz);
        root.add(edgeBar);
      }
    }

    // Recessed Front Bay Cavity (+Z face at z = +0.83)
    if (isT2) {
      const bayRecess = new Mesh(innerBayPlaneGeo, t2Cavity);
      bayRecess.position.set(0, 1.96, 0.832);
      root.add(bayRecess);
    }

    // 8 Horizontal Server Blades / Rack Slots along +Z front face
    const ledBars = [];
    const ledSprites = [];
    const bladeCount = 8;
    const topBladeY = 3.16;
    const pitch = 0.34;
    const handleInst = new InstancedMesh(boxGeo, isT2 ? t2SteelRim : t1LinePrimary, bladeCount * 2);

    for (let i = 0; i < bladeCount; i++) {
      const y = topBladeY - i * pitch;
      const blade = new Mesh(bladeGeo, isT2 ? t2DarkMetal : t1HoloBlade);
      blade.position.set(0, y, 0.84);
      root.add(blade);
      root.add(positionObj(new LineSegments(bladeEdges, isT2 ? t2EdgeTrim : t1LineSecondary), 0, y, 0.84));

      // Front perforation grille on left portion of each bay
      if (isT2) {
        const g = new Mesh(grilleGeo, t2GrilleMat);
        g.position.set(-0.21, y, 0.878);
        root.add(g);
      }

      // Metallic rack grab handles left & right
      m.makeScale(0.036, 0.21, 0.045).setPosition(-0.635, y, 0.875);
      handleInst.setMatrixAt(i * 2, m);
      m.makeScale(0.036, 0.21, 0.045).setPosition(0.635, y, 0.875);
      handleInst.setMatrixAt(i * 2 + 1, m);

      // Horizontal Glowing Status Strip + micro activity dots on right side of blade
      const stripMat = isT2 ? t2TealEmissive.clone() : t1LedMat.clone();
      track(stripMat);
      const strip = new Mesh(boxGeo, stripMat);
      strip.scale.set(0.28, 0.032, 0.018);
      strip.position.set(0.36, y + 0.025, 0.882);
      root.add(strip);
      ledBars.push({ mesh: strip, mat: stripMat, phase: i * 0.72 });

      if (isT2) {
        // Vertical glowing corner strip along top/side frame accents
        const halo = new Sprite(track(new SpriteMaterial({
          map: glowTealTex,
          transparent: true,
          opacity: 0.45,
          blending: AdditiveBlending,
          depthWrite: false,
        })));
        halo.position.set(0.36, y + 0.025, 0.905);
        halo.scale.set(0.62, 0.22, 1);
        root.add(halo);
        ledSprites.push(halo);
      } else {
        // T1 inner holographic rack divider wireframe lines (crisp CAD blueprint look)
        root.add(positionObj(new LineSegments(shelfEdges, t1LineSecondary), 0, y - 0.14, 0));
      }
    }
    handleInst.instanceMatrix.needsUpdate = true;
    root.add(handleInst);

    // Side Face (-X = -0.83) Cooling Louvers & Vertical Frame Trim
    const sideLouvers = new InstancedMesh(boxGeo, isT2 ? t2SteelRim : t1LineSecondary, 14);
    for (let i = 0; i < 14; i++) {
      const ly = i < 7 ? 2.55 + i * 0.095 : 0.78 + (i - 7) * 0.095;
      m.makeScale(0.03, 0.04, 1.16).setPosition(-0.838, ly, 0);
      sideLouvers.setMatrixAt(i, m);
    }
    sideLouvers.instanceMatrix.needsUpdate = true;
    root.add(sideLouvers);

    // T2 Rich Vertical Edge Light Strips & Corner Chassis Screws
    if (isT2) {
      for (const xPos of [-0.74, 0.74]) {
        const edgeGlow = new Mesh(boxGeo, t2CyanBeamMat);
        edgeGlow.scale.set(0.02, 2.74, 0.02);
        edgeGlow.position.set(xPos, 1.97, 0.855);
        root.add(edgeGlow);
      }
      // Micro SMD capacitor blocks around pedestal collar
      const smdInst = new InstancedMesh(boxGeo, t2DarkMetal, 16);
      for (let i = 0; i < 16; i++) {
        const angle = (i / 16) * Math.PI * 2;
        const rad = 1.48;
        m.makeScale(0.11, 0.055, 0.08).setPosition(Math.cos(angle) * rad, 0.34, Math.sin(angle) * rad);
        smdInst.setMatrixAt(i, m);
      }
      smdInst.instanceMatrix.needsUpdate = true;
      root.add(smdInst);
    }

    return { ledBars, ledSprites };
  }

  const t1Hardware = buildSharedHardware(t1Root, false);
  const t2Hardware = buildSharedHardware(t2Root, true);

  // =========================================================================
  // Motherboard Circuit Paths + Animated Energy Pulses
  // =========================================================================
  const circuitPulses = [];
  const pulseGeo = track(new BoxGeometry(0.08, 0.025, 0.08));

  function addCircuitPath(root, pts, isT2, phaseOffset) {
    const vectors = pts.map((p) => new Vector3(p[0], p[1], p[2]));
    const curve = new CatmullRomCurve3(vectors, false, 'catmullrom', 0.08);
    const tubeGeo = track(new TubeGeometry(curve, lowQuality ? 16 : 28, isT2 ? 0.014 : 0.01, 4, false));
    const mat = track(new MeshBasicMaterial({
      color: isT2 ? 0x3ef0e4 : 0x52a8ff,
      transparent: true,
      opacity: isT2 ? 0.76 : 0.42,
      blending: AdditiveBlending,
      depthWrite: false,
    }));
    root.add(new Mesh(tubeGeo, mat));

    // Terminal pad ring at the end of the floor trace
    const endPt = vectors[vectors.length - 1];
    const pad = new Mesh(
      track(new RingGeometry(0.04, 0.085, 16)),
      track(new MeshBasicMaterial({
        color: isT2 ? 0x62fff4 : 0x70beff,
        side: DoubleSide,
        transparent: true,
        opacity: isT2 ? 0.85 : 0.5,
        blending: AdditiveBlending,
        depthWrite: false,
      }))
    );
    pad.rotation.x = -Math.PI / 2;
    pad.position.set(endPt.x, 0.018, endPt.z);
    root.add(pad);

    // Vertical faint tether rising toward floating folder
    const pulseMat = track(new MeshBasicMaterial({
      color: isT2 ? 0xa4fff8 : 0x9ad4ff,
      transparent: true,
      opacity: isT2 ? 0.95 : 0.6,
      blending: AdditiveBlending,
      depthWrite: false,
    }));
    const pulse = new Mesh(pulseGeo, pulseMat);
    root.add(pulse);
    circuitPulses.push({
      curve,
      mesh: pulse,
      mat: pulseMat,
      isT2,
      speed: isT2 ? 0.34 : 0.22,
      offset: phaseOffset,
    });
  }

  // Orthogonal + 45-degree Manhattan floor trace routes from pedestal outward
  FILESYSTEM_NODES.forEach((node, idx) => {
    const [nx, , nz] = node.pos;
    const sx = Math.sign(nx) * 1.45;
    const sz = Math.sign(nz || 1) * 1.45;
    const mx = Math.sign(nx) * (Math.abs(nx) * 0.68 + 0.5);
    const pts = [
      [sx, 0.04, sz * 0.65],
      [mx, 0.02, sz],
      [nx * 0.88, 0.018, nz * 0.88],
      [nx, 0.018, nz],
    ];
    if (node.side === 'shared') {
      addCircuitPath(t1Root, pts, false, idx * 0.29);
      addCircuitPath(t2Root, pts, true, idx * 0.29);
    } else {
      addCircuitPath(t2Root, pts, true, idx * 0.23);
    }
  });

  // Extra dense T2 secondary PCB bus traces matching right-side richness in reference
  const extraT2Traces = [
    [[1.3, 0.04, 0.2], [2.2, 0.018, 0.2], [2.6, 0.018, 0.55], [3.6, 0.018, 0.55]],
    [[1.2, 0.04, -0.7], [2.1, 0.018, -0.95], [2.95, 0.018, -0.95], [3.5, 0.018, -1.45]],
    [[0.4, 0.04, 1.35], [0.4, 0.018, 2.5], [0.95, 0.018, 3.15], [1.9, 0.018, 3.15]],
    [[1.5, 0.04, 1.1], [2.45, 0.018, 1.45], [3.8, 0.018, 1.45]],
  ];
  extraT2Traces.forEach((pts, i) => addCircuitPath(t2Root, pts, true, 0.41 + i * 0.19));

  // =========================================================================
  // Interactive Floating Holographic Folders & Documents
  // =========================================================================
  const interactiveMeshesT1 = [];
  const interactiveMeshesT2 = [];
  const nodeVisuals = [];

  function buildFloatingNode(root, meta, isT2, idx) {
    const holder = new Group();
    holder.position.set(meta.pos[0], meta.pos[1], meta.pos[2]);

    const isDoc = meta.kind === 'document';
    const geo = isDoc ? docGeo : folderGeo;
    const edgeGeo = isDoc ? docEdges : folderEdges;

    const glassMat = track(new MeshPhysicalMaterial({
      color: isT2 ? 0x3ef0e8 : 0x4ea8ff,
      emissive: isT2 ? 0x16808a : 0x164a92,
      emissiveIntensity: isT2 ? 0.85 : 0.55,
      transparent: true,
      opacity: isT2 ? 0.34 : 0.22,
      roughness: 0.15,
      metalness: 0.1,
      depthWrite: false,
    }));

    const lineMat = track(new LineBasicMaterial({
      color: isT2 ? 0x7efffa : 0x7ac8ff,
      transparent: true,
      opacity: isT2 ? 0.96 : 0.86,
    }));

    const solidMesh = new Mesh(geo, glassMat);
    solidMesh.userData.nodeId = meta.id;
    holder.add(solidMesh);

    const outline = new LineSegments(edgeGeo, lineMat);
    holder.add(outline);

    if (isDoc && isT2) {
      const lines = new Mesh(docLinesGeo, track(new MeshBasicMaterial({
        map: docTexT2,
        transparent: true,
        opacity: 0.92,
        depthWrite: false,
      })));
      lines.position.z = 0.024;
      holder.add(lines);
    }

    // Soft additive halo sprite behind floating hologram
    const halo = new Sprite(track(new SpriteMaterial({
      map: isT2 ? glowTealTex : glowBlueTex,
      transparent: true,
      opacity: isT2 ? 0.42 : 0.28,
      blending: AdditiveBlending,
      depthWrite: false,
    })));
    halo.scale.set(0.88, 0.88, 1);
    holder.add(halo);

    // Faint vertical tether beam connecting down to motherboard trace pad
    const beamH = Math.max(0.2, meta.pos[1] - 0.16);
    const beamGeo = track(new CylinderGeometry(0.004, 0.012, beamH, 6));
    const beamMat = track(new MeshBasicMaterial({
      color: isT2 ? 0x50f0e4 : 0x5aaeff,
      transparent: true,
      opacity: isT2 ? 0.26 : 0.18,
      blending: AdditiveBlending,
      depthWrite: false,
    }));
    const beam = new Mesh(beamGeo, beamMat);
    beam.position.set(0, -meta.pos[1] * 0.5 + 0.05, 0);
    holder.add(beam);

    // Orient toward camera isometric view nicely
    holder.rotation.y = -0.58;
    root.add(holder);

    if (isT2) interactiveMeshesT2.push(solidMesh);
    else interactiveMeshesT1.push(solidMesh);

    return {
      holder,
      solidMesh,
      glassMat,
      lineMat,
      halo,
      baseY: meta.pos[1],
      phase: idx * 0.95,
      isT2,
      meta,
    };
  }

  FILESYSTEM_NODES.forEach((meta, idx) => {
    if (meta.side === 'shared') {
      nodeVisuals.push(buildFloatingNode(t1Root, meta, false, idx));
      nodeVisuals.push(buildFloatingNode(t2Root, meta, true, idx));
    } else {
      nodeVisuals.push(buildFloatingNode(t2Root, meta, true, idx));
    }
  });

  // Subtle geometric center alignment marker
  function positionObj(obj, x, y, z) {
    obj.position.set(x, y, z);
    return obj;
  }

  let pulseBoost = 0;
  let stageTierBias = 0.5; // 0 = T1 emphasized, 1 = T2 emphasized

  function update({ elapsed, dt, hoveredId, selectedId, activeTier }) {
    const time = elapsed || 0;
    const t2Active = activeTier === 'T2' ? 1 : 0;
    stageTierBias += (t2Active - stageTierBias) * (1 - Math.exp(-dt * 2.2));
    pulseBoost = Math.max(0, pulseBoost - dt * 0.72);

    t1HoloShell.uniforms.uTime.value = time;
    t1HoloBlade.uniforms.uTime.value = time;
    t1HoloShell.uniforms.uIntensity.value = 1.05 - stageTierBias * 0.15;

    // Gentle synchronized idle motion keeps both towers pixel-locked
    const idleY = Math.sin(time * 0.45) * 0.012;
    t1Root.position.y = idleY;
    t2Root.position.y = idleY;

    // LED wave along server front panel
    for (const bar of t2Hardware.ledBars) {
      const wave = 0.65 + 0.35 * Math.sin(time * 1.25 - bar.phase);
      const boost = 1.0 + stageTierBias * 0.45 + pulseBoost * 1.1;
      bar.mat.emissiveIntensity = (2.2 + wave * 1.8) * boost;
    }
    for (const bar of t1Hardware.ledBars) {
      const wave = 0.5 + 0.5 * Math.sin(time * 0.95 - bar.phase);
      bar.mat.opacity = 0.35 + wave * 0.38;
    }

    // Circuit energy pulses flowing along motherboard traces
    for (const p of circuitPulses) {
      const rate = p.speed * 0.65 * (1.0 + stageTierBias * 0.45 + pulseBoost * 0.85);
      const u = (time * rate + p.offset) % 1;
      p.curve.getPointAt(u, p.mesh.position);
      const fade = Math.sin(u * Math.PI);
      p.mat.opacity = (p.isT2 ? 0.92 : 0.58) * fade;
      const sc = 0.75 + fade * 0.55;
      p.mesh.scale.set(sc, 1, sc);
    }

    // Floating holographic filesystem folders/documents
    for (const v of nodeVisuals) {
      const isFocused = v.meta.id === hoveredId || v.meta.id === selectedId;
      const targetScale = isFocused ? 1.14 : 1.0;
      const nextScale = v.holder.scale.x + (targetScale - v.holder.scale.x) * (1 - Math.exp(-dt * 5.0));
      v.holder.scale.set(nextScale, nextScale, nextScale);
      v.holder.position.y = v.baseY + Math.sin(time * 0.78 + v.phase) * 0.048;
      v.lineMat.opacity = isFocused ? 1.0 : (v.isT2 ? 0.88 : 0.78);
      v.glassMat.opacity = isFocused ? 0.52 : (v.isT2 ? 0.32 : 0.2);
      v.halo.material.opacity = isFocused ? 0.72 : (v.isT2 ? 0.38 : 0.25);
    }
  }

  return {
    t1Root,
    t2Root,
    interactiveMeshesT1,
    interactiveMeshesT2,
    nodeVisuals,
    triggerTransitionPulse() {
      pulseBoost = 1.0;
    },
    update,
    dispose() {
      for (const item of disposables) {
        if (item && typeof item.dispose === 'function') item.dispose();
      }
    },
  };
}
