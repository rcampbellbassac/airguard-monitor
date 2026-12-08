"use strict";

const connection = document.querySelector("#connection");
const sensors = document.querySelector("#sensors");
const receivers = document.querySelector("#receivers");
const timeFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "medium",
});

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function timestamp(value) {
  if (value == null) return null;
  const date = new Date(typeof value === "number" && Math.abs(value) < 1e11 ? value * 1e3 : value);
  return Number.isFinite(date.getTime()) ? timeFormat.format(date) : null;
}

function reading(label, value, unit, digits) {
  const item = element("div");
  const available = Number.isFinite(value);
  const text = available ? value.toFixed(digits) + unit : "Unavailable";
  item.append(element("dt", label), element("dd", text, available ? "" : "unavailable"));
  return item;
}

function renderSensor(sensor) {
  const card = element("article");
  const data = element("dl", undefined, "readings");
  data.append(
    reading("Temperature", sensor.temperature, " °C", 1),
    reading("Humidity", sensor.humidity, "%", 0),
  );
  const updated = timestamp(sensor.updated_at);
  card.append(
    element("h3", sensor.label || sensor.id),
    data,
    element("p", updated ? "Reading updated " + updated : "Waiting for sensor data", "detail"),
  );
  return card;
}

function renderReceiver(receiver, labels) {
  const card = element("article");
  const updated = timestamp(receiver.updated_at);
  card.append(
    element("h3", receiver.label || receiver.id),
    element("p", updated ? "Receiver update " + updated : "Waiting for receiver update", "detail"),
  );

  const list = element("ul");
  for (const observation of receiver.sensors || []) {
    const item = element("li");
    const seen = timestamp(observation.last_seen);
    const signal = Number.isFinite(observation.rssi) ? observation.rssi + " dBm" : "Signal unavailable";
    item.append(
      element("strong", labels.get(observation.id) || observation.id),
      element("p", seen ? signal + " · Seen " + seen : signal, "detail"),
    );
    list.append(item);
  }

  if (list.children.length) card.append(list);
  else card.append(element("p", "No sensors seen", "detail"));
  return card;
}

let loaded = false;

async function refresh() {
  try {
    const response = await fetch("/api/state", {
      cache: "no-store",
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw new Error("State request failed");
    const state = await response.json();
    const labels = new Map(state.sensors.map(sensor => [sensor.id, sensor.label]));
    const sensorCards = state.sensors.map(renderSensor);
    const receiverCards = state.receivers.map(receiver => renderReceiver(receiver, labels));
    sensors.replaceChildren(...(sensorCards.length ? sensorCards : [element("p", "No sensors configured")]));
    receivers.replaceChildren(...(receiverCards.length ? receiverCards : [element("p", "No receivers reporting")]));
    connection.textContent = "Refreshing every 15 seconds";
    loaded = true;
  } catch {
    connection.textContent = loaded ? "Update unavailable · Showing last received data" : "Dashboard data unavailable";
    if (!loaded) {
      sensors.replaceChildren(element("p", "Waiting for dashboard data"));
      receivers.replaceChildren(element("p", "Waiting for dashboard data"));
    }
  } finally {
    setTimeout(refresh, 15_000);
  }
}

refresh();
