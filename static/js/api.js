async function api(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`${res.status} ${path}`);
  return res.json();
}

const GRADIENTS = {
  "112": { 0.2: "#edf8e9", 0.4: "#bae4b3", 0.6: "#74c476", 0.8: "#31a354", 1.0: "#006d2c" },
  "113": { 0.2: "#f1eef6", 0.4: "#bdc9e1", 0.6: "#74a9cf", 0.8: "#2b8cbe", 1.0: "#045a8d" },
  "114": { 0.2: "#f7f4f9", 0.4: "#c994c7", 0.6: "#df65b0", 0.8: "#dd1c77", 1.0: "#980043" },
  model: { 0.2: "#fdd0a2", 0.4: "#fd8d3c", 0.6: "#f16913", 0.8: "#d94801", 1.0: "#7f2704" },
};

const PALETTE = {
  "112": ["#edf8e9", "#bae4b3", "#74c476", "#31a354", "#006d2c"],
  "113": ["#f1eef6", "#bdc9e1", "#74a9cf", "#2b8cbe", "#045a8d"],
  "114": ["#f7f4f9", "#c994c7", "#df65b0", "#dd1c77", "#980043"],
  model: ["#fdd0a2", "#fd8d3c", "#f16913", "#d94801", "#7f2704"],
};

function layerKey(layer) {
  if (String(layer).startsWith("112")) return "112";
  if (String(layer).startsWith("113")) return "113";
  if (String(layer).startsWith("114")) return "114";
  return "model";
}

function colorFor(intensity, layer) {
  const pal = PALETTE[layerKey(layer)];
  if (intensity >= 0.95) return pal[4];
  if (intensity >= 0.8) return pal[3];
  if (intensity >= 0.6) return pal[2];
  if (intensity >= 0.4) return pal[1];
  return pal[0];
}
