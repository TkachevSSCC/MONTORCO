/* Официальные планы НГУ; координаты датчиков задаются относительно изображения. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const validFloor = (value) => value !== "" && value != null && Number.isInteger(Number(value)) && Number(value) >= 0 && Number(value) <= 5;
  const key = "montorco-floor-assignments";
  let assignments = {};
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "{}");
    if (saved && typeof saved === "object" && !Array.isArray(saved)) {
      assignments = Object.fromEntries(Object.entries(saved).map(([id, assignment]) => [
        id, { ...assignment, building: assignment.building || "education" },
      ]));
    }
  } catch { /* При недоступном хранилище можно работать до закрытия страницы. */ }
  let sensors = [];
  let floor = 1;
  let building = "education";
  try {
    const savedBuilding = localStorage.getItem("montorco-building");
    if (savedBuilding === "kpa") building = savedBuilding;
    const savedFloor = Number(localStorage.getItem(`montorco-floor-${building}`));
    if (validFloor(savedFloor)) floor = savedFloor;
  } catch {}
  let placing = false;
  let zoom = 100;
  function selectView(view) {
    const map = view === "map";
    $("floors-section").hidden = !map;
    $("sensors-section").hidden = map;
    $("view-map").setAttribute("aria-pressed", String(map));
    $("view-sensors").setAttribute("aria-pressed", String(!map));
    try { localStorage.setItem("montorco-view", map ? "map" : "sensors"); } catch {}
    if (!map) {
      $("floor-sidebar").hidden = true;
      $("placement-toggle").setAttribute("aria-expanded", "false");
      document.querySelector(".floor-layout").classList.remove("is-editing");
      placing = false;
      $("floor-plan").classList.remove("is-placing");
    }
  }
  $("view-sensors").addEventListener("click", () => selectView("sensors"));
  $("view-map").addEventListener("click", () => selectView("map"));
  try { selectView(localStorage.getItem("montorco-view")); } catch { selectView("sensors"); }
  $("placement-toggle").addEventListener("click", () => {
    selectView("map");
    const panel = $("floor-sidebar");
    panel.hidden = !panel.hidden;
    $("placement-toggle").setAttribute("aria-expanded", String(!panel.hidden));
    document.querySelector(".floor-layout").classList.toggle("is-editing", !panel.hidden);
    if (!panel.hidden) {
      panel.scrollIntoView({ behavior: "smooth", block: "center" });
      $("floor-sensor").focus({ preventScroll: true });
    } else {
      placing = false;
      $("floor-plan").classList.remove("is-placing");
    }
  });
  const buildings = {
    education: {
      name: "учебный корпус №1",
      slug: "Uchebniy-korpus-n1",
      firstPage: 2237723,
      plans: [
        "/upload/iblock/9c7/NSU_Plan_Education_0_level.jpg",
        "/upload/iblock/942/NSU_Plan_Education_1_level.jpg",
        "/upload/iblock/e89/0mjdhn3sl8kpicqts022lk1vvn1hi8t1/NSU_Plan_Education_2_level.png",
        "/upload/iblock/1f0/tirowyyi6kwsss0ogz7mj4uhah27fa9p/NSU_Plan_Education_3_level.png",
        "/upload/iblock/2ee/diogikb3fzuyjbl5of9mz1ahlatnre4e/NSU_Plan_Education_4_level_%D1%84%D0%BE%D1%82%D0%BE%D1%88%D0%BE%D0%BF.png",
        "/upload/iblock/311/NSU_Plan_Education_5_level.jpg",
      ],
    },
    kpa: {
      name: "КПА",
      slug: "kpa",
      firstPage: 4450719,
      plans: [
        "/upload/iblock/5cc/l5b8z70rw398nidcl2jsl7l70mcpmvnl/%D0%9F%D0%BB%D0%B0%D0%BD%D0%B8%D1%80%D0%BE%D0%B2%D0%BA%D0%B8%20%D0%9A%D0%9F%D0%90%20%D0%BF%D0%BE%D1%8D%D1%82%D0%B0%D0%B6%D0%BD%D1%8B%D0%B5%20-%200.jpg",
        "/upload/iblock/1ed/6zbgg77s1zt4t0eo8t1ksuuxxgsl552y/%D0%9F%D0%BB%D0%B0%D0%BD%D0%B8%D1%80%D0%BE%D0%B2%D0%BA%D0%B8%20%D0%9A%D0%9F%D0%90%20%D0%BF%D0%BE%D1%8D%D1%82%D0%B0%D0%B6%D0%BD%D1%8B%D0%B5%20-%201.jpg",
        "/upload/iblock/812/bjizuewmrzz4mqrsg3xjmcoyv181dpqc/%D0%9F%D0%BB%D0%B0%D0%BD%D0%B8%D1%80%D0%BE%D0%B2%D0%BA%D0%B8%20%D0%9A%D0%9F%D0%90%20%D0%BF%D0%BE%D1%8D%D1%82%D0%B0%D0%B6%D0%BD%D1%8B%D0%B5%20-%202.jpg",
        "/upload/iblock/add/ltuo8z1y9lockz1ymq5d6k5kvem0nwsl/%D0%9F%D0%BB%D0%B0%D0%BD%D0%B8%D1%80%D0%BE%D0%B2%D0%BA%D0%B8%20%D0%9A%D0%9F%D0%90%20%D0%BF%D0%BE%D1%8D%D1%82%D0%B0%D0%B6%D0%BD%D1%8B%D0%B5%20-%203.jpg",
        "/upload/iblock/f36/ip3cabrtg7m27c4bg28q054j3qj8eoh3/%D0%9F%D0%BB%D0%B0%D0%BD%D0%B8%D1%80%D0%BE%D0%B2%D0%BA%D0%B8%20%D0%9A%D0%9F%D0%90%20%D0%BF%D0%BE%D1%8D%D1%82%D0%B0%D0%B6%D0%BD%D1%8B%D0%B5%20-%204.jpg",
        "/upload/iblock/6b9/hdnl8p22rkyc5ktru8rsh11i357x1gjl/%D0%9F%D0%BB%D0%B0%D0%BD%D0%B8%D1%80%D0%BE%D0%B2%D0%BA%D0%B8%20%D0%9A%D0%9F%D0%90%20%D0%BF%D0%BE%D1%8D%D1%82%D0%B0%D0%B6%D0%BD%D1%8B%D0%B5%20-%205.jpg",
      ],
    },
  };
  const hasPoint = (a) => Number.isFinite(a?.x) && Number.isFinite(a?.y) && a.x >= 0 && a.x <= 100 && a.y >= 0 && a.y <= 100;
  const quality = (s) => !s.online || !Number.isFinite(s.co2) ? "lost" : s.co2 >= 1400 ? "high" : s.co2 >= 800 ? "warm" : "fresh";
  const name = (s) => s.meta?.name || "CO₂ датчик";

  function fillForm() {
    const id = $("floor-sensor").value;
    const sensor = sensors.find((item) => item.id === id);
    const assignment = assignments[id];
    if (assignment && assignment.building !== building) {
      building = assignment.building;
      $("building-number").value = building;
      floor = Number(assignment.floor);
    }
    $("floor-name").value = sensor?.meta?.name || "";
    $("floor-assignment").value = validFloor(assignment?.floor) ? assignment.floor : floor;
    $("floor-room").value = assignment?.room || "";
  }

  function render() {
    const buildingInfo = buildings[building];
    $("floor-label").textContent = floor === 0 ? "ЦОКОЛЬ" : String(floor).padStart(2, "0");
    const image = $("floor-image");
    const planKey = `${building}:${floor}`;
    if (image.dataset.plan !== planKey) {
      image.dataset.floor = floor;
      image.dataset.plan = planKey;
      zoom = 100;
      image.src = `https://www.nsu.ru${buildingInfo.plans[floor]}`;
      image.alt = `План: ${floor === 0 ? "цоколь" : `${floor} этаж`}, ${buildingInfo.name}, НГУ`;
      $("floor-image-status").textContent = "Загрузка плана…";
    }
    $("floor-source").href = `https://www.nsu.ru/n/university/maps/${buildingInfo.slug}/${buildingInfo.firstPage + floor}/`;
    $("floor-number").value = floor;
    $("floor-down").disabled = floor === 0;
    $("floor-up").disabled = floor === 5;
    const placed = sensors.filter((s) => assignments[s.id]?.building === building
      && Number(assignments[s.id]?.floor) === floor);
    $("floor-summary").textContent = `${placed.length} точек · ${placed.filter((s) => s.online).length} на связи`;
    $("floor-empty").hidden = placed.length > 0;
    const container = $("floor-points");
    const focusId = container.contains(document.activeElement) ? document.activeElement.dataset.id : null;
    container.replaceChildren();
    $("floor-unplaced").replaceChildren();
    for (const sensor of placed) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `floor-point ${quality(sensor)}`;
      button.dataset.id = sensor.id;
      const assignment = assignments[sensor.id];
      if (hasPoint(assignment)) {
        button.style.left = `${assignment.x}%`;
        button.style.top = `${assignment.y}%`;
      }
      button.setAttribute("aria-pressed", String($("floor-sensor").value === sensor.id));
      const label = document.createElement("span");
      label.textContent = assignments[sensor.id].room || name(sensor);
      const value = document.createElement("strong");
      value.textContent = sensor.online && Number.isFinite(sensor.co2) ? `${sensor.co2} ppm` : "нет данных";
      const temp = document.createElement("small");
      temp.textContent = sensor.online && Number.isFinite(sensor.temp) ? `${sensor.temp.toFixed(1)} °C` : "нет связи";
      button.title = name(sensor);
      button.append(label, value, temp);
      button.addEventListener("click", () => {
        $("floor-sensor").value = sensor.id;
        fillForm();
        const picker = $("sensor-picker");
        picker.value = sensor.id;
        picker.dispatchEvent(new Event("change"));
      });
      (hasPoint(assignment) ? container : $("floor-unplaced")).append(button);
      if (!hasPoint(assignment)) button.title = `${name(sensor)} — положение на плане не указано`;
      if (focusId === sensor.id) button.focus({ preventScroll: true });
    }
  }

  function update(snapshot) {
    sensors = snapshot.sensors || [];
    const select = $("floor-sensor");
    const previous = select.value;
    const signature = JSON.stringify(sensors.map((s) => [s.id, name(s)]));
    if (select.dataset.signature !== signature) {
      select.dataset.signature = signature;
      select.replaceChildren();
      select.add(new Option("Выберите датчик", ""));
      for (const sensor of sensors) select.add(new Option(name(sensor), sensor.id));
      if (sensors.some((s) => s.id === previous)) select.value = previous;
      fillForm();
    }
    $("floor-save").disabled = !sensors.length;
    $("floor-name-save").disabled = !sensors.length;
    $("floor-remove").disabled = !sensors.length;
    $("floor-place").disabled = !sensors.length;
    $("test-critical-alert").disabled = !select.value;
    $("test-forecast-alert").disabled = !select.value;
    render();
  }

  function changeFloor(next) {
    if (validFloor(next)) floor = Number(next);
    try { localStorage.setItem(`montorco-floor-${building}`, String(floor)); } catch {}
    placing = false;
    $("floor-plan").classList.remove("is-placing");
    render();
  }
  $("building-number").addEventListener("change", (event) => {
    building = event.target.value in buildings ? event.target.value : "education";
    try { localStorage.setItem("montorco-building", building); } catch {}
    floor = Number(localStorage.getItem(`montorco-floor-${building}`) || 1);
    if (!validFloor(floor)) floor = 1;
    placing = false;
    $("floor-plan").classList.remove("is-placing");
    const assignment = assignments[$("floor-sensor").value];
    if (assignment?.building === building && validFloor(assignment.floor)) {
      floor = Number(assignment.floor);
    }
    render();
  });
  $("floor-down").addEventListener("click", () => changeFloor(floor - 1));
  $("floor-up").addEventListener("click", () => changeFloor(floor + 1));
  $("floor-number").addEventListener("change", (e) => changeFloor(e.target.value));
  $("floor-sensor").addEventListener("change", () => {
    fillForm();
    $("building-number").value = building;
    $("test-critical-alert").disabled = !$("floor-sensor").value;
    $("test-forecast-alert").disabled = !$("floor-sensor").value;
    render();
  });
  $("floor-name-save").addEventListener("click", async () => {
    const id = $("floor-sensor").value;
    if (!id) {
      $("floor-feedback").textContent = "Сначала выберите датчик";
      return;
    }
    try {
      const response = await fetch("api/sensors/name", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sensor_id: id, name: $("floor-name").value.trim() }),
      });
      if (!response.ok) throw new Error("name save failed");
      $("floor-feedback").textContent = "Имя датчика сохранено";
      const stateResponse = await fetch("api/state");
      if (stateResponse.ok) {
        const snapshot = await stateResponse.json();
        update(snapshot);
        window.dispatchEvent(new CustomEvent("montorco:name-updated", { detail: snapshot }));
      }
    } catch {
      $("floor-feedback").textContent = "Не удалось сохранить имя датчика";
    }
  });
  async function persist() {
    try {
      localStorage.setItem(key, JSON.stringify(assignments));
      const id = $("floor-sensor").value;
      const assignment = assignments[id];
      if (id && assignment) {
        const response = await fetch("api/sensors/location", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sensor_id: id, ...assignment }),
        });
        if (!response.ok) throw new Error("location save failed");
      }
      $("floor-feedback").textContent = "Расположение сохранено на сервере";
    } catch {
      $("floor-feedback").textContent = "Не удалось сохранить расположение на сервере";
    }
    render();
  }
  $("floor-save").addEventListener("click", () => {
    const id = $("floor-sensor").value;
    if (!id || !validFloor($("floor-assignment").value)) {
      $("floor-feedback").textContent = "Выберите цоколь или этаж от 1 до 5";
      return;
    }
    floor = Number($("floor-assignment").value);
    assignments[id] = { ...(assignments[id]?.building === building && Number(assignments[id]?.floor) === floor ? assignments[id] : {}), floor, building, room: $("floor-room").value.trim() };
    persist();
  });
  $("floor-remove").addEventListener("click", () => {
    const id = $("floor-sensor").value;
    delete assignments[id];
    try { localStorage.setItem(key, JSON.stringify(assignments)); } catch {}
    fetch(`api/sensors/location/${encodeURIComponent(id)}`, { method: "DELETE" })
      .then((response) => { if (!response.ok) throw new Error("location delete failed"); })
      .then(() => { $("floor-feedback").textContent = "Датчик убран со схемы"; })
      .catch(() => { $("floor-feedback").textContent = "Не удалось удалить расположение на сервере"; });
    render();
    fillForm();
  });
  async function testAlert(action) {
    const id = $("floor-sensor").value;
    if (!id) {
      $("floor-feedback").textContent = "Сначала выберите датчик";
      return;
    }
    const button = action === "critical" ? $("test-critical-alert") : $("test-forecast-alert");
    button.disabled = true;
    $("floor-feedback").textContent = "Отправка тестового уведомления…";
    try {
      const response = await fetch("api/sensors/test-alert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sensor_id: id, action }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || "test alert failed");
      $("floor-feedback").textContent = result.message;
    } catch (error) {
      $("floor-feedback").textContent = error.message || "Не удалось отправить тестовое уведомление";
    } finally {
      button.disabled = false;
    }
  }
  $("test-critical-alert").addEventListener("click", () => testAlert("critical"));
  $("test-forecast-alert").addEventListener("click", () => testAlert("forecast"));
  const eventHistory = $("event-history");
  const eventHistoryToggle = $("event-history-toggle");
  eventHistoryToggle.addEventListener("click", async () => {
    eventHistory.hidden = !eventHistory.hidden;
    eventHistoryToggle.setAttribute("aria-expanded", String(!eventHistory.hidden));
    if (eventHistory.hidden) return;
    const status = $("event-history-status");
    const list = $("event-history-list");
    status.textContent = "Загрузка истории…";
    list.replaceChildren();
    try {
      const response = await fetch("api/sigma/log?limit=100", { cache: "no-store" });
      if (!response.ok) throw new Error("Не удалось загрузить историю событий");
      const data = await response.json();
      const relevantTypes = new Set([
        "co2_threshold_exceeded",
        "co2_threshold_predicted",
        "co2_threshold_predicted_test",
      ]);
      const events = [...(data.events || [])]
        .filter((event) => relevantTypes.has(event.event_type || event.payload?.event_type))
        .reverse();
      if (!events.length) {
        status.textContent = "Событий пока нет";
        return;
      }
      status.textContent = `Последние ${events.length} событий`;
      for (const event of events) {
        const item = document.createElement("li");
        const title = document.createElement("b");
        const time = event.logged_at ? new Date(event.logged_at).toLocaleString("ru-RU") : "Время неизвестно";
        title.textContent = `${event.status === "sent" ? "Отправлено" : "Ошибка отправки"} · ${time}`;
        const description = document.createElement("span");
        description.textContent = event.description || event.payload?.event_type || "Событие";
        item.append(title, description);
        const detail = event.error || event.message || event.payload?.message;
        if (detail) {
          const message = document.createElement("span");
          message.textContent = detail;
          item.append(message);
        }
        list.append(item);
      }
    } catch (error) {
      status.textContent = error.message || "Не удалось загрузить историю событий";
    }
  });
  window.addEventListener("montorco:state", (event) => update(event.detail));
  $("floor-image").addEventListener("load", () => {
    $("floor-image-status").textContent = "";
    setZoom(zoom);
  });
  $("floor-image").addEventListener("error", () => { $("floor-image-status").textContent = "План не загрузился. Откройте его по ссылке «Источник: НГУ»."; });
  function setZoom(value) {
    zoom = Math.max(100, Math.min(400, value));
    const image = $("floor-image");
    const viewport = document.querySelector(".floor-viewport");
    const ratio = image.naturalWidth && image.naturalHeight ? image.naturalWidth / image.naturalHeight : 1;
    const fittedWidth = Math.min(viewport.clientWidth, viewport.clientHeight * ratio);
    $("floor-plan").style.width = `${fittedWidth * zoom / 100}px`;
    $("floor-zoom-reset").textContent = `${zoom}%`;
    if (zoom === 100) {
      viewport.scrollTop = 0;
      viewport.scrollLeft = 0;
    }
  }
  new ResizeObserver(() => setZoom(zoom)).observe(document.querySelector(".floor-viewport"));
  $("floor-zoom-in").addEventListener("click", () => setZoom(zoom + 50));
  $("floor-zoom-out").addEventListener("click", () => setZoom(zoom - 50));
  $("floor-zoom-reset").addEventListener("click", () => setZoom(100));
  $("floor-place").addEventListener("click", () => {
    changeFloor($("floor-assignment").value);
    placing = true;
    $("floor-plan").classList.add("is-placing");
    $("floor-feedback").textContent = "Нажмите нужное место на плане. Esc — отменить.";
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") changeFloor(floor); });
  $("floor-plan").addEventListener("click", (e) => {
    if (!placing || e.target.closest("button") || !$("floor-image").naturalWidth) return;
    const id = $("floor-sensor").value;
    if (!id) return;
    const rect = $("floor-plan").getBoundingClientRect();
    assignments[id] = { floor, building, room: $("floor-room").value.trim(),
      x: Math.max(0, Math.min(100, (e.clientX - rect.left) / rect.width * 100)),
      y: Math.max(0, Math.min(100, (e.clientY - rect.top) / rect.height * 100)) };
    changeFloor(floor);
    persist();
  });
  fetch("api/sensors/locations").then((r) => r.json()).then((data) => {
    assignments = Object.fromEntries(Object.entries(data.locations || {}).map(([id, assignment]) => [
      id, { ...assignment, building: assignment.building || "education" },
    ]));
    try { localStorage.setItem(key, JSON.stringify(assignments)); } catch {}
    render();
  }).catch(() => {}).then(() => fetch("api/state")).then((r) => r.json()).then(update).catch(() => {
    $("floor-summary").textContent = "Нет связи с сервером";
  });
  $("building-number").value = building;
  render();
})();
