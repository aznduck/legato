// The whole song as one strip: melody in red, left hand in blue, higher notes further up.
export function drawMap(canvas, song, marks = []) {
  const ratio = devicePixelRatio || 1, {clientWidth, clientHeight} = canvas;
  canvas.width = clientWidth * ratio;
  canvas.height = clientHeight * ratio;
  if (!song || !song.notes.length || !clientWidth) return;
  const paint = canvas.getContext('2d'), style = getComputedStyle(canvas);
  paint.scale(ratio, ratio);
  const pitches = song.notes.flatMap(note => note[2]);
  const low = Math.min(...pitches), high = Math.max(...pitches);
  const across = clientWidth / (song.bars * song.barSeconds), pad = 5;
  const thick = Math.max(2, Math.min(4, clientHeight / (high - low + 1)));
  const y = pitch => pad + (high - pitch) / Math.max(1, high - low) * (clientHeight - 2 * pad - thick);
  for (const melody of [0, 1]) {
    paint.fillStyle = style.getPropertyValue(melody ? '--right' : '--left');
    paint.globalAlpha = melody ? 1 : 0.6;
    for (const [start, length, notes, isMelody] of song.notes) {
      if (isMelody !== melody) continue;
      for (const pitch of notes) paint.fillRect(start * across, y(pitch), Math.max(1.2, length * across - 0.4), thick);
    }
  }
  // Bars worth checking by ear are underlined.
  paint.globalAlpha = 1;
  paint.fillStyle = style.color;
  for (const bar of marks) paint.fillRect((bar - 1) * song.barSeconds * across, clientHeight - 3, Math.max(4, song.barSeconds * across), 3);
}
