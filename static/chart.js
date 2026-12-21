const histogramData = document.querySelector("#histogram-data");

if (histogramData) {
  const canvas = document.querySelector("canvas");
  const channels = JSON.parse(histogramData.textContent);
  new ResizeObserver(() => drawHistogram(canvas, channels)).observe(canvas);
}

function drawHistogram(canvas, channels) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  ctx.font = '12px "Segoe UI", sans-serif';

  const max = Math.max(...channels.flat());
  const magnitude = 10 ** Math.floor(Math.log10(Math.max(1, max / 4)));
  const interval = Math.ceil(max / (4 * magnitude)) * magnitude;
  const limit = Math.ceil(max / interval) * interval;
  const formatCount = new Intl.NumberFormat("ru-RU");
  const left = Math.ceil(ctx.measureText(formatCount.format(limit)).width) + 12;
  const right = width - 16;
  const top = 21;
  const bottom = height - 39;
  const plotWidth = right - left;
  const plotHeight = bottom - top;
  const y = (count) => bottom - (count / limit) * plotHeight;

  ctx.fillStyle = "#4b6660";
  ctx.fillText("Число пикселей", left, 13);
  ctx.textAlign = "right";
  for (let count = 0; count <= limit; count += interval) {
    const position = y(count);
    ctx.fillText(formatCount.format(count), left - 7, position + 4);
    ctx.strokeStyle = "#d6e2dc";
    ctx.beginPath();
    ctx.moveTo(left, position);
    ctx.lineTo(right, position);
    ctx.stroke();
  }

  ctx.textAlign = "center";
  for (const level of [0, 64, 128, 192, 255]) {
    ctx.fillText(String(level), left + plotWidth * level / 255, bottom + 15);
  }
  ctx.fillText("Интенсивность канала", (left + right) / 2, height - 6);

  const colors = ["#b2384a", "#278350", "#315eb5"];
  const binWidth = plotWidth / 256;
  channels.forEach((counts, channel) => {
    ctx.fillStyle = colors[channel];
    counts.forEach((count, level) => {
      if (count > 0) {
        const subBin = binWidth / 3;
        ctx.fillRect(left + level * binWidth + channel * subBin, y(count), subBin, bottom - y(count));
      }
    });
  });
}
