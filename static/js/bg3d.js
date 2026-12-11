// Animated 3D background: floating translucent "stock boxes" (three.js).
// If three.js cannot load (no internet), the page simply keeps its gradient background.
import * as THREE from "https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.min.js";

const canvas = document.getElementById("bg3d");
if (canvas && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
  const intensity = Number(canvas.dataset.intensity || 1);
  const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 1.5));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(55, 1, 0.1, 100);
  camera.position.z = 14;

  // Colours follow the logo theme: gold (Bodyzone), pink + deep teal (Spa Kora), both on the main pages
  const cls = document.body.className;
  const PALETTE = cls.includes("theme-bodyzone") ? [0xe2b84a, 0xf4e07a, 0xb07a22, 0xfff1b8, 0xc8902e]
    : cls.includes("theme-spakora") ? [0xe99aae, 0xf1b3c2, 0x3b8fb0, 0x16425b, 0xd97a94]
    : [0xe2b84a, 0xe99aae, 0xf4e07a, 0x3b8fb0, 0xf1b3c2];
  scene.add(new THREE.AmbientLight(0xfff4e0, 0.7));
  const key = new THREE.PointLight(PALETTE[0], 60, 60); key.position.set(6, 6, 10); scene.add(key);
  const rim = new THREE.PointLight(PALETTE[2], 50, 60); rim.position.set(-8, -5, 6); scene.add(rim);

  const colors = PALETTE;
  const boxes = [];
  const count = Math.round(26 * intensity);
  for (let i = 0; i < count; i++) {
    const s = 0.4 + Math.random() * 1.1;
    const geo = new THREE.BoxGeometry(s, s, s);
    const color = colors[i % colors.length];
    const mat = new THREE.MeshStandardMaterial({ color, transparent: true, opacity: 0.22, roughness: 0.25, metalness: 0.6 });
    const mesh = new THREE.Mesh(geo, mat);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geo),
      new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.65 }));
    mesh.add(edges);
    mesh.position.set((Math.random() - 0.5) * 26, (Math.random() - 0.5) * 16, (Math.random() - 0.5) * 10 - 2);
    mesh.userData = { rx: (Math.random() - 0.5) * 0.01, ry: (Math.random() - 0.5) * 0.012,
                      vy: 0.004 + Math.random() * 0.008, phase: Math.random() * 6.28 };
    scene.add(mesh); boxes.push(mesh);
  }

  // faint particle field
  const pts = new THREE.BufferGeometry();
  const n = Math.round(400 * intensity), arr = new Float32Array(n * 3);
  for (let i = 0; i < n * 3; i++) arr[i] = (Math.random() - 0.5) * 40;
  pts.setAttribute("position", new THREE.BufferAttribute(arr, 3));
  const field = new THREE.Points(pts, new THREE.PointsMaterial({ color: PALETTE[1], size: 0.05, transparent: true, opacity: 0.6 }));
  scene.add(field);

  let mx = 0, my = 0;
  addEventListener("pointermove", (e) => { mx = e.clientX / innerWidth - 0.5; my = e.clientY / innerHeight - 0.5; });

  function resize() {
    renderer.setSize(innerWidth, innerHeight, false);
    camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix();
  }
  addEventListener("resize", resize); resize();

  let t = 0;
  function loop() {
    t += 0.016;
    for (const b of boxes) {
      b.rotation.x += b.userData.rx; b.rotation.y += b.userData.ry;
      b.position.y += b.userData.vy;
      b.position.x += Math.sin(t + b.userData.phase) * 0.002;
      if (b.position.y > 9) b.position.y = -9;
    }
    field.rotation.y += 0.0006;
    camera.position.x += (mx * 2.2 - camera.position.x) * 0.03;
    camera.position.y += (-my * 1.6 - camera.position.y) * 0.03;
    camera.lookAt(0, 0, 0);
    renderer.render(scene, camera);
    requestAnimationFrame(loop);
  }
  loop();
}
