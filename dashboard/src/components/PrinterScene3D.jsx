import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { useReducedMotion } from "../hooks/useReducedMotion";
import { cn } from "../lib/utils";

const REGION_LOCAL_XZ = {
  top_left: [-1.05, -1.05],
  top_right: [1.05, -1.05],
  bottom_left: [-1.05, 1.05],
  bottom_right: [1.05, 1.05],
  center: [0, 0],
  full: [0, 0],
};

function verdictHexColor(outcome) {
  if (outcome === "better") return 0x7fd18c;
  if (outcome === "worse") return 0xe2685c;
  if (outcome === "inconclusive") return 0x8a8580;
  return 0x9a9186;
}

function nearestCheckpoint(printedLayer, checkpoints) {
  let best = checkpoints[0] ?? printedLayer;
  let bestDist = Infinity;
  for (const cp of checkpoints) {
    const d = Math.abs(cp - printedLayer);
    if (d < bestDist) {
      bestDist = d;
      best = cp;
    }
  }
  return best;
}

/**
 * Co-hero Three.js printer twin styled strictly in the Phase 9 warm-black/bronze palette:
 * - Background 0x070503, warm bed/frame materials, neutral off-white toolhead nozzle
 * - Verdict overlay patch strictly #7fd18c / #8a8580 / #e2685c (never amber)
 * - 1 rev / 30s auto-orbit stopping on drag and resuming 3s after release
 * - Animated extrusion + click raycast to select checkpoint layers
 */
export function PrinterScene3D({
  layerData,
  layers,
  onSelectLayer,
  maxLayer = 30,
  highlighted = false,
}) {
  const reduced = useReducedMotion();
  const containerRef = useRef(null);
  const stateRef = useRef(null);
  const checkpointsRef = useRef([5, 10, 15, 20]);
  const layerDataRef = useRef(layerData);
  const onSelectRef = useRef(onSelectLayer);
  const reducedRef = useRef(reduced);
  const [hoveredLayer, setHoveredLayer] = useState(null);

  checkpointsRef.current = layers?.length ? layers.map((l) => l.layer) : [5, 10, 15, 20];
  layerDataRef.current = layerData;
  onSelectRef.current = onSelectLayer;
  reducedRef.current = reduced;

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return undefined;

    const unitPerLayer = 0.095;
    const initialW = Math.max(300, container.clientWidth);
    const initialH = Math.max(430, container.clientHeight);

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(initialW, initialH);
    renderer.setClearColor(0x070503, 1);
    container.innerHTML = "";
    container.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(35, initialW / initialH, 0.1, 100);
    const orbit = { yaw: 0.68, pitch: 0.54, radius: 13.0 };

    const updateCamera = () => {
      const cosP = Math.cos(orbit.pitch);
      camera.position.set(
        orbit.radius * cosP * Math.sin(orbit.yaw),
        orbit.radius * Math.sin(orbit.pitch) + 1.35,
        orbit.radius * cosP * Math.cos(orbit.yaw)
      );
      camera.lookAt(0, 1.35, 0);
    };

    scene.add(new THREE.AmbientLight(0xe8e2d9, 0.72));
    const keyLight = new THREE.DirectionalLight(0xfff4e6, 1.12);
    keyLight.position.set(8, 15, 10);
    scene.add(keyLight);
    const rimLight = new THREE.DirectionalLight(0x9a9186, 0.45);
    rimLight.position.set(-10, 7, -8);
    scene.add(rimLight);

    // 225x225mm warm anodized build plate
    const bedPlate = new THREE.Mesh(
      new THREE.BoxGeometry(9.0, 0.18, 9.0),
      new THREE.MeshStandardMaterial({
        color: 0x0e0b08,
        roughness: 0.78,
        metalness: 0.2,
      })
    );
    bedPlate.position.y = -0.09;
    scene.add(bedPlate);

    const bedGrid = new THREE.GridHelper(9.0, 9, 0x3a322a, 0x1e1914);
    bedGrid.position.y = 0.004;
    scene.add(bedGrid);

    const frameMat = new THREE.MeshStandardMaterial({
      color: 0x26201a,
      roughness: 0.55,
      metalness: 0.55,
    });
    const pillarGeo = new THREE.BoxGeometry(0.28, 7.6, 0.28);
    const leftPillar = new THREE.Mesh(pillarGeo, frameMat);
    leftPillar.position.set(-5.0, 3.8, 0);
    const rightPillar = new THREE.Mesh(pillarGeo, frameMat);
    rightPillar.position.set(5.0, 3.8, 0);
    const topBar = new THREE.Mesh(new THREE.BoxGeometry(10.28, 0.26, 0.3), frameMat);
    topBar.position.set(0, 7.65, 0);
    scene.add(leftPillar, rightPillar, topBar);

    const gantryGroup = new THREE.Group();
    const xRail = new THREE.Mesh(
      new THREE.BoxGeometry(9.8, 0.16, 0.16),
      new THREE.MeshStandardMaterial({
        color: 0x564d44,
        roughness: 0.45,
        metalness: 0.6,
      })
    );
    gantryGroup.add(xRail);

    const toolheadGroup = new THREE.Group();
    const shroud = new THREE.Mesh(
      new THREE.BoxGeometry(0.55, 0.72, 0.55),
      new THREE.MeshStandardMaterial({
        color: 0x3b332b,
        roughness: 0.5,
        metalness: 0.45,
      })
    );
    shroud.position.y = 0.44;
    toolheadGroup.add(shroud);

    const nozzleCone = new THREE.Mesh(
      new THREE.ConeGeometry(0.11, 0.26, 12),
      new THREE.MeshStandardMaterial({
        color: 0xe8e2d9,
        roughness: 0.35,
        metalness: 0.7,
      })
    );
    nozzleCone.rotation.x = Math.PI;
    nozzleCone.position.y = 0.13;
    toolheadGroup.add(nozzleCone);

    gantryGroup.add(toolheadGroup);
    scene.add(gantryGroup);

    const partSizeUnits = (layerDataRef.current?.geometry?.part_size_mm?.[0] ?? 80) / 25;
    const partSlices = [];
    const partGroup = new THREE.Group();
    const sliceHitTargets = [];

    for (let i = 0; i < maxLayer; i += 1) {
      const layerNum = i + 1;
      const checkpoint = nearestCheckpoint(layerNum, checkpointsRef.current);
      const baseColor = layerNum >= 20 ? 0x9a9186 : 0x766e65;

      const sliceMat = new THREE.MeshStandardMaterial({
        color: baseColor,
        roughness: 0.68,
        metalness: 0.08,
      });
      const sliceGeo = new THREE.BoxGeometry(
        partSizeUnits,
        unitPerLayer * 0.9,
        partSizeUnits
      );
      const mesh = new THREE.Mesh(sliceGeo, sliceMat);
      mesh.position.y = i * unitPerLayer + unitPerLayer * 0.45;
      mesh.userData = { layerCheckpoint: checkpoint, printedLayer: layerNum };
      partGroup.add(mesh);
      partSlices.push(mesh);
      sliceHitTargets.push(mesh);

      if (checkpointsRef.current.includes(layerNum)) {
        const ghostMat = new THREE.MeshBasicMaterial({
          color: 0x3a322a,
          transparent: true,
          opacity: 0.08,
          depthWrite: false,
        });
        const ghostMesh = new THREE.Mesh(
          new THREE.BoxGeometry(partSizeUnits, unitPerLayer * 4.5, partSizeUnits),
          ghostMat
        );
        ghostMesh.position.y = Math.max(0.25, (layerNum - 2.5) * unitPerLayer);
        ghostMesh.userData = { layerCheckpoint: layerNum, isGhost: true };
        partGroup.add(ghostMesh);
        sliceHitTargets.push(ghostMesh);
      }
    }
    scene.add(partGroup);

    const defectMat = new THREE.MeshStandardMaterial({
      color: 0x7fd18c,
      roughness: 0.45,
    });
    const defectPatch = new THREE.Mesh(
      new THREE.BoxGeometry(partSizeUnits * 0.34, 0.03, partSizeUnits * 0.34),
      defectMat
    );
    defectPatch.visible = false;
    scene.add(defectPatch);

    const syncSceneToLayer = (displayLayer, activeData) => {
      const targetFloored = Math.max(1, Math.floor(displayLayer));
      const frac = Math.max(0.12, displayLayer - Math.floor(displayLayer));
      const exactTopLayer = activeData?.layer ?? 20;

      for (let i = 0; i < partSlices.length; i += 1) {
        const slice = partSlices[i];
        const lNum = i + 1;
        if (lNum <= Math.ceil(displayLayer)) {
          slice.visible = true;
          const isPartialTop = lNum > targetFloored && displayLayer > 1;
          slice.scale.y = isPartialTop ? frac : 1;
          slice.position.y =
            i * unitPerLayer + unitPerLayer * 0.45 * slice.scale.y;
          const isHighlight = lNum === Math.min(maxLayer, Math.round(displayLayer));
          slice.material.emissive.setHex(isHighlight ? 0x1c1712 : 0x000000);
        } else {
          slice.visible = false;
        }
      }

      const totalHeight = Math.max(1, displayLayer) * unitPerLayer;
      const [txMm = 112.5, tyMm = 112.5] = activeData?.geometry?.toolhead_mm ?? [];
      const sceneX = Math.max(-4.2, Math.min(4.2, (txMm - 112.5) / 25));
      const sceneZ = Math.max(-4.2, Math.min(4.2, (tyMm - 112.5) / 25));

      gantryGroup.position.set(0, totalHeight + 0.04, sceneZ);
      toolheadGroup.position.set(sceneX, 0, 0);

      const region = activeData?.geometry?.defect_region;
      const outcome = activeData?.geometry?.defect_outcome;
      const settled = Math.abs(displayLayer - exactTopLayer) < 0.35;
      if (region && (outcome || (activeData?.vision?.defect_class && activeData.vision.defect_class !== "clean")) && settled) {
        const isFull = region === "full";
        defectPatch.scale.x = isFull ? 0.96 / 0.34 : 1;
        defectPatch.scale.z = isFull ? 0.96 / 0.34 : 1;
        const [rx, rz] = REGION_LOCAL_XZ[region] ?? [0, 0];
        const hex = verdictHexColor(outcome);
        defectMat.color.setHex(hex);
        defectPatch.position.set(rx, totalHeight + 0.02, rz);
        defectPatch.visible = true;
      } else {
        defectPatch.visible = false;
      }
    };

    const raycaster = new THREE.Raycaster();
    const pointerNdc = new THREE.Vector2();
    let dragging = false;
    let downX = 0;
    let downY = 0;
    let lastX = 0;
    let lastY = 0;
    let autoOrbitPaused = false;
    let resumeTimer = null;

    const pauseAutoOrbit = () => {
      autoOrbitPaused = true;
      if (resumeTimer) {
        clearTimeout(resumeTimer);
        resumeTimer = null;
      }
    };

    const scheduleAutoOrbitResume = () => {
      if (resumeTimer) clearTimeout(resumeTimer);
      resumeTimer = setTimeout(() => {
        autoOrbitPaused = false;
      }, 3000);
    };

    const dom = renderer.domElement;

    const pickCheckpoint = (clientX, clientY) => {
      const rect = dom.getBoundingClientRect();
      pointerNdc.x = ((clientX - rect.left) / rect.width) * 2 - 1;
      pointerNdc.y = -((clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointerNdc, camera);
      const hits = raycaster.intersectObjects(sliceHitTargets, false);
      const visibleHit = hits.find((h) => h.object.visible);
      return visibleHit ? visibleHit.object.userData.layerCheckpoint : null;
    };

    const onDown = (e) => {
      dragging = true;
      downX = e.clientX;
      downY = e.clientY;
      lastX = e.clientX;
      lastY = e.clientY;
      pauseAutoOrbit();
    };

    const onMove = (e) => {
      if (dragging) {
        const dx = e.clientX - lastX;
        const dy = e.clientY - lastY;
        lastX = e.clientX;
        lastY = e.clientY;
        orbit.yaw -= dx * 0.008;
        orbit.pitch = Math.min(1.28, Math.max(0.14, orbit.pitch + dy * 0.008));
        updateCamera();
        renderer.render(scene, camera);
        return;
      }

      if (e.target === dom) {
        setHoveredLayer(pickCheckpoint(e.clientX, e.clientY));
      }
    };

    const onUp = (e) => {
      if (!dragging) return;
      dragging = false;
      scheduleAutoOrbitResume();

      const travel = Math.hypot(e.clientX - downX, e.clientY - downY);
      if (travel < 5 && e.target === dom) {
        const clickedCheckpoint = pickCheckpoint(e.clientX, e.clientY);
        if (clickedCheckpoint !== null && onSelectRef.current) {
          onSelectRef.current(clickedCheckpoint);
        }
      }
    };

    const onWheel = (e) => {
      e.preventDefault();
      orbit.radius = Math.min(22, Math.max(7.2, orbit.radius + e.deltaY * 0.009));
      pauseAutoOrbit();
      scheduleAutoOrbitResume();
      updateCamera();
      renderer.render(scene, camera);
    };

    dom.addEventListener("pointerdown", onDown);
    dom.addEventListener("wheel", onWheel, { passive: false });
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);

    const resizeObserver = new ResizeObserver(() => {
      const nextW = Math.max(300, container.clientWidth);
      const nextH = Math.max(430, container.clientHeight);
      camera.aspect = nextW / nextH;
      camera.updateProjectionMatrix();
      renderer.setSize(nextW, nextH);
      updateCamera();
      renderer.render(scene, camera);
    });
    resizeObserver.observe(container);

    const ORBIT_RAD_PER_SEC = (Math.PI * 2) / 30;
    let displayLayer = layerDataRef.current?.layer ?? 20;
    let targetLayer = displayLayer;
    let lastTime = performance.now();
    let rafId = null;

    stateRef.current = {
      setTargetLayer: (nextLayer) => {
        targetLayer = nextLayer;
        if (reducedRef.current) {
          displayLayer = nextLayer;
          syncSceneToLayer(displayLayer, layerDataRef.current);
          updateCamera();
          renderer.render(scene, camera);
        }
      },
      renderImmediate: () => {
        syncSceneToLayer(displayLayer, layerDataRef.current);
        updateCamera();
        renderer.render(scene, camera);
      },
    };

    syncSceneToLayer(displayLayer, layerDataRef.current);
    updateCamera();
    renderer.render(scene, camera);

    const tick = (now) => {
      const dt = Math.min(0.05, Math.max(0, (now - lastTime) / 1000));
      lastTime = now;

      let dirty = false;
      if (!reducedRef.current && !autoOrbitPaused && !dragging) {
        orbit.yaw += ORBIT_RAD_PER_SEC * dt;
        dirty = true;
      }

      if (Math.abs(targetLayer - displayLayer) > 0.01) {
        if (reducedRef.current) {
          displayLayer = targetLayer;
        } else {
          const step = Math.sign(targetLayer - displayLayer) * Math.min(
            Math.abs(targetLayer - displayLayer),
            Math.max(12, Math.abs(targetLayer - displayLayer) * 5.2) * dt
          );
          displayLayer += step;
        }
        syncSceneToLayer(displayLayer, layerDataRef.current);
        dirty = true;
      }

      if (dirty) {
        updateCamera();
        renderer.render(scene, camera);
      }

      rafId = requestAnimationFrame(tick);
    };

    rafId = requestAnimationFrame(tick);

    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      if (resumeTimer) clearTimeout(resumeTimer);
      resizeObserver.disconnect();
      dom.removeEventListener("pointerdown", onDown);
      dom.removeEventListener("wheel", onWheel);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      renderer.dispose();
      stateRef.current = null;
    };
  }, [maxLayer]);

  useEffect(() => {
    if (stateRef.current && layerData) {
      stateRef.current.setTargetLayer(layerData.layer);
      stateRef.current.renderImmediate();
    }
  }, [layerData]);

  const isSyntheticGeo = Boolean(layerData?.geometry?.synthetic);
  const [tx, ty, tz] = layerData?.geometry?.toolhead_mm ?? [null, null, null];

  return (
    <section
      className={cn(
        "flex h-full min-h-[480px] flex-col border bg-[var(--bg-raised)]",
        highlighted ? "border-[var(--accent)]" : "border-[var(--hairline)]"
      )}
    >
      <header className="flex items-center justify-between gap-2 border-b border-[var(--hairline)] px-4 py-2">
        <div className="flex items-center gap-2">
          <h2 className="font-structure text-[12px] font-semibold tracking-[0.04em] text-[var(--text-primary)] uppercase">
            3D Printer State
          </h2>
          <span className="font-mono-duty border border-[var(--hairline-strong)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[10px] tracking-[0.06em] text-[var(--text-secondary)] uppercase">
            {isSyntheticGeo ? "Synthetic Geometry" : "Schematic Twin"}
          </span>
        </div>
        <span className="font-mono-duty text-[11px] text-[var(--text-secondary)]">
          L{String(layerData.layer).padStart(2, "0")} / {maxLayer}
        </span>
      </header>

      <div className="relative min-h-[430px] flex-1 bg-[var(--bg-base)]">
        <div
          ref={containerRef}
          className={cn(
            "h-full w-full",
            hoveredLayer !== null ? "cursor-pointer" : "cursor-grab active:cursor-grabbing"
          )}
          aria-label={`Three.js printer twin synchronized to layer ${layerData.layer}`}
        />

        {hoveredLayer !== null && (
          <div className="font-mono-duty pointer-events-none absolute top-2.5 left-2.5 border border-[var(--accent)] bg-[var(--bg-raised)] px-2 py-1 text-[11px] text-[var(--accent)]">
            Click part to select Layer {hoveredLayer}
          </div>
        )}

        <div className="font-mono-duty pointer-events-none absolute right-2.5 bottom-2.5 left-2.5 flex items-center justify-between gap-2 border border-[var(--hairline)] bg-[var(--bg-raised)] px-3 py-1.5 text-[11px] text-[var(--text-secondary)]">
          <span>
            Toolhead:{" "}
            {tx !== null && ty !== null && tz !== null ? (
              <span className="text-[var(--text-primary)]">
                X{tx.toFixed(1)} Y{ty.toFixed(1)} Z{tz.toFixed(1)}
              </span>
            ) : (
              <span>Not recorded</span>
            )}
          </span>
          <span>Drag orbit · Wheel zoom · Click part</span>
        </div>
      </div>
    </section>
  );
}
