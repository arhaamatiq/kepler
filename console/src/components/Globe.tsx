import * as Cesium from "cesium";
import { useEffect, useRef, useState } from "react";
import type { Fleet, Plan, PlanChange, Scenario } from "../types";

interface Props {
  scenario: Scenario;
  plan: Plan;
  fleet: Fleet | null;
  selected: PlanChange | null;
  focus: string | null; // satellite to fly to
  playing: boolean;
  speed: number;
  onTick: (seconds: number) => void;
}

const COLOR = {
  nominal: Cesium.Color.fromCssColorString("#6fd3ff"),
  derated: Cesium.Color.fromCssColorString("#ffb454"),
  outage: Cesium.Color.fromCssColorString("#ff5d5d"),
  planned: Cesium.Color.fromCssColorString("#9fb4c8").withAlpha(0.85),
  waiting: Cesium.Color.fromCssColorString("#4a5a6b").withAlpha(0.6),
  urgent: Cesium.Color.fromCssColorString("#ff4fa3"),
  beam: Cesium.Color.fromCssColorString("#7dffb0"),
  moved: Cesium.Color.fromCssColorString("#ffb454"),
  dropped: Cesium.Color.fromCssColorString("#ff5d5d"),
  scheduled: Cesium.Color.fromCssColorString("#7dffb0"),
};

function epochOf(scenario: Scenario): Cesium.JulianDate {
  return Cesium.JulianDate.fromIso8601(scenario.epoch.endsWith("Z") ? scenario.epoch : `${scenario.epoch}Z`);
}

// The globe: satellites moving along their precomputed tracks, targets
// coloured by what the plan does with them, and a beam whenever an
// observation is under way at the clock's current time.
export function Globe({ scenario, plan, fleet, selected, focus, playing, speed, onTick }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<Cesium.Viewer | null>(null);
  const satellites = useRef<Cesium.CzmlDataSource | null>(null);
  const targets = useRef<Cesium.PointPrimitiveCollection | null>(null);
  const beams = useRef<Cesium.PolylineCollection | null>(null);
  const positions = useRef(new Map<string, Cesium.Cartesian3>());
  const [tracksLoaded, setTracksLoaded] = useState(false);
  const planRef = useRef(plan);
  planRef.current = plan;
  const tickRef = useRef(onTick);
  tickRef.current = onTick;

  // One viewer for the life of the scenario.
  useEffect(() => {
    if (!container.current) return;
    const viewer = new Cesium.Viewer(container.current, {
      baseLayer: Cesium.ImageryLayer.fromProviderAsync(
        Cesium.TileMapServiceImageryProvider.fromUrl(Cesium.buildModuleUrl("Assets/Textures/NaturalEarthII")),
      ),
      baseLayerPicker: false,
      geocoder: false,
      homeButton: false,
      sceneModePicker: false,
      navigationHelpButton: false,
      animation: false,
      timeline: false,
      fullscreenButton: false,
      infoBox: false,
      selectionIndicator: false,
      // The track file carries its own clock; the plan's clock is the one that counts.
      automaticallyTrackDataSourceClocks: false,
    });
    viewerRef.current = viewer;
    const scene = viewer.scene;
    scene.globe.enableLighting = true;
    scene.globe.baseColor = Cesium.Color.fromCssColorString("#0b1622");
    scene.backgroundColor = Cesium.Color.fromCssColorString("#05080d");
    if (scene.skyAtmosphere) scene.skyAtmosphere.brightnessShift = -0.3;
    (viewer.cesiumWidget.creditContainer as HTMLElement).style.display = "none";

    const start = epochOf(scenario);
    const clock = viewer.clock;
    clock.startTime = start.clone();
    clock.stopTime = Cesium.JulianDate.addSeconds(start, scenario.horizon_s, new Cesium.JulianDate());
    clock.currentTime = Cesium.JulianDate.addSeconds(start, planRef.current.now_s, new Cesium.JulianDate());
    clock.clockRange = Cesium.ClockRange.CLAMPED;
    clock.shouldAnimate = false;

    targets.current = scene.primitives.add(new Cesium.PointPrimitiveCollection());
    beams.current = scene.primitives.add(new Cesium.PolylineCollection());

    let cancelled = false;
    Cesium.CzmlDataSource.load(`/czml/${scenario.id}.czml`).then((source) => {
      if (cancelled) return;
      for (const entity of source.entities.values) {
        entity.point = new Cesium.PointGraphics({ pixelSize: 5, color: COLOR.nominal, outlineColor: Cesium.Color.BLACK, outlineWidth: 1 });
        entity.path = new Cesium.PathGraphics({
          leadTime: 0,
          trailTime: 900,
          width: 1,
          material: new Cesium.ColorMaterialProperty(COLOR.nominal.withAlpha(0.35)),
        });
      }
      viewer.dataSources.add(source);
      satellites.current = source;
      setTracksLoaded(true);
    });

    // Each frame: report the clock and draw a beam for every observation in progress.
    const remove = clock.onTick.addEventListener(() => {
      const seconds = Cesium.JulianDate.secondsDifference(clock.currentTime, start);
      tickRef.current(seconds);
      const lines = beams.current;
      const source = satellites.current;
      if (!lines || !source) return;
      lines.removeAll();
      for (const a of planRef.current.assignments) {
        if (seconds < a.start_s - 20 || seconds > a.end_s + 20) continue;
        const sat = source.entities.getById(a.satellite)?.position?.getValue(clock.currentTime);
        const target = targetPosition.get(a.task);
        if (!sat || !target) continue;
        lines.add({
          positions: [sat, target],
          width: seconds >= a.start_s && seconds <= a.end_s ? 2.5 : 1,
          material: Cesium.Material.fromType("Color", { color: (a.urgent ? COLOR.urgent : COLOR.beam).withAlpha(0.9) }),
        });
      }
    });

    const targetPosition = new Map<string, Cesium.Cartesian3>();
    for (const task of scenario.tasks) {
      targetPosition.set(task.id, Cesium.Cartesian3.fromDegrees(task.longitude, task.latitude, 0));
    }
    positions.current = targetPosition;

    viewer.camera.setView({ destination: Cesium.Cartesian3.fromDegrees(-20, 15, 15_000_000) });
    return () => {
      cancelled = true;
      remove();
      viewer.destroy();
      viewerRef.current = null;
      satellites.current = null;
      setTracksLoaded(false);
    };
  }, [scenario]);

  // Targets: repaint whenever the plan or the selected change moves.
  useEffect(() => {
    const points = targets.current;
    if (!points) return;
    points.removeAll();
    const planned = new Map(plan.assignments.map((a) => [a.task, a]));
    const touched = new Map((selected?.changes ?? []).map((c) => [c.task, c.kind]));
    for (const task of scenario.tasks) {
      const position = positions.current.get(task.id);
      if (!position) continue;
      const kind = touched.get(task.id);
      const revealed = task.id in plan.urgent_revealed;
      if (task.urgent_pool && !revealed) continue; // not known to the planner yet
      let color = planned.has(task.id) ? COLOR.planned : COLOR.waiting;
      let size = planned.has(task.id) ? 3 : 2;
      if (revealed) [color, size] = [COLOR.urgent, 8];
      if (kind) [color, size] = [COLOR[kind], Math.max(size, 7)];
      points.add({ position, color, pixelSize: size, outlineColor: Cesium.Color.BLACK.withAlpha(0.6), outlineWidth: kind || revealed ? 1 : 0 });
    }
  }, [scenario, plan, selected]);

  // Satellites: colour by readiness.
  useEffect(() => {
    const source = satellites.current;
    if (!source || !fleet) return;
    for (const row of fleet.satellites) {
      const entity = source.entities.getById(row.satellite);
      if (!entity?.point) continue;
      const color = COLOR[row.state];
      entity.point.color = new Cesium.ConstantProperty(color);
      entity.point.pixelSize = new Cesium.ConstantProperty(row.state === "nominal" ? 5 : 8);
      if (entity.path) entity.path.material = new Cesium.ColorMaterialProperty(color.withAlpha(0.35));
    }
  }, [fleet, tracksLoaded]);

  useEffect(() => {
    const viewer = viewerRef.current;
    if (!viewer) return;
    viewer.clock.multiplier = speed;
    viewer.clock.shouldAnimate = playing;
  }, [playing, speed]);

  // The plan's clock only moves forward: if a disruption arrives later than
  // the globe's time, jump there so the picture matches the plan.
  useEffect(() => {
    const viewer = viewerRef.current;
    if (!viewer) return;
    const start = epochOf(scenario);
    if (Cesium.JulianDate.secondsDifference(viewer.clock.currentTime, start) < plan.now_s) {
      viewer.clock.currentTime = Cesium.JulianDate.addSeconds(start, plan.now_s, new Cesium.JulianDate());
    }
  }, [scenario, plan.now_s]);

  useEffect(() => {
    const viewer = viewerRef.current;
    const entity = focus ? satellites.current?.entities.getById(focus) : undefined;
    const position = entity?.position?.getValue(viewer!.clock.currentTime);
    if (!viewer || !position) return;
    const carto = Cesium.Cartographic.fromCartesian(position);
    viewer.camera.flyTo({
      destination: Cesium.Cartesian3.fromRadians(carto.longitude, carto.latitude, 9_000_000),
      duration: 1.2,
    });
  }, [focus]);

  return <div ref={container} className="globe" />;
}
