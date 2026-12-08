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

function reading(label, text, available) {
  const item = element("div");
  item.append(element("dt", label), element("dd", available ? text : "Unavailable", available ? "" : "unavailable"));
  return item;
}

function renderSensor(sensor) {
  const card = element("article");
  const data = element("dl", undefined, "readings");
  const hasTemp = Number.isFinite(sensor.temperature);
  const tempF = hasTemp ? sensor.temperature * 9 / 5 + 32 : NaN;
  const tempText = hasTemp ? `${tempF.toFixed(1)} °F` : "";
  const tempSub = hasTemp ? `${sensor.temperature.toFixed(1)} °C` : null;

  const tempItem = reading("Temperature", tempText, hasTemp);
  if (tempSub) tempItem.append(element("p", tempSub, "sub"));

  const hasHum = Number.isFinite(sensor.humidity);
  const humItem = reading("Humidity", hasHum ? `${sensor.humidity.toFixed(1)}%` : "", hasHum);

  const hasBat = Number.isFinite(sensor.battery);
  const batItem = reading("Battery", hasBat ? `${Math.round(sensor.battery)}%` : "", hasBat);

  data.append(tempItem, humItem, batItem);

  const updated = timestamp(sensor.updated_at);
  const via = sensor.source ? ` via ${sensor.source}` : "";
  card.append(
    element("h3", sensor.label || sensor.id),
    data,
    element("p", updated ? `Updated ${updated}${via}` : "Waiting for sensor data", "detail"),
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
    const parts = [signal];
    if (Number.isFinite(observation.temperature)) {
      const f = observation.temperature * 9 / 5 + 32;
      parts.push(`${f.toFixed(1)} °F (${observation.temperature.toFixed(1)} °C)`);
    }
    if (Number.isFinite(observation.humidity)) parts.push(`${observation.humidity.toFixed(0)}% RH`);
    if (seen) parts.push("Seen " + seen);
    item.append(
      element("strong", labels.get(observation.id) || observation.id),
      element("p", parts.join(" · "), "detail"),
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
