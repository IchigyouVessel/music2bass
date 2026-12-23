#!/usr/bin/env node
/**
 * Music2Bass score.json -> Guitar Pro 7+ (.gp) exporter and alphaTab read-back validator.
 * Node is used only for deterministic export/validation; the frontend has no build step.
 */
import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';
import * as alphaTab from '@coderline/alphatab';

const OPEN_MIDI = [28, 33, 38, 43];
const ALPHATAB_TUNING_HIGH_TO_LOW = [43, 38, 33, 28]; // G2 D2 A1 E1, alphaTab's string order
const BASE_DURATIONS = [3840, 1920, 960, 480, 240];
const EXPECTED_TUNING_TEXT = 'G2 D2 A1 E1';

function fail(message, details = undefined) {
  const error = new Error(message);
  error.details = details;
  throw error;
}

function escapeAlphaTexString(value) {
  return String(value ?? '')
    .replace(/\\/g, '\\\\')
    .replace(/"/g, '\\"')
    .replace(/[\r\n]+/g, ' ');
}

function formatNumber(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) fail(`invalid numeric value: ${value}`);
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(4)));
}

export function splitDuration(ticks) {
  let remaining = Number(ticks);
  if (!Number.isInteger(remaining) || remaining <= 0 || remaining % 240 !== 0) {
    fail(`duration ${ticks} is not on the sixteenth-note grid`);
  }
  const result = [];
  for (const base of BASE_DURATIONS) {
    while (remaining >= base) {
      result.push(base);
      remaining -= base;
    }
  }
  if (remaining !== 0) fail(`unable to split duration ${ticks}`);
  return result;
}

export function expandScoreBeats(score) {
  const beats = [];
  for (const bar of score.bars) {
    let cursor = 0;
    for (const event of bar.events) {
      const pieces = splitDuration(event.duration_ticks);
      for (let i = 0; i < pieces.length; i += 1) {
        const piece = pieces[i];
        if (event.kind === 'rest') {
          beats.push({
            bar_index: bar.index,
            duration_ticks: piece,
            is_rest: true,
            fret: null,
            string_index: null,
            midi: null,
            tie_destination: false,
          });
        } else {
          beats.push({
            bar_index: bar.index,
            duration_ticks: piece,
            is_rest: false,
            fret: Number(event.fret),
            string_index: Number(event.string_index),
            midi: Number(event.midi),
            tie_destination: Boolean(event.tie_from_prev || i > 0),
          });
        }
        cursor += piece;
      }
    }
    if (cursor !== bar.length_ticks) {
      fail(`bar ${bar.index + 1} event duration ${cursor} != ${bar.length_ticks}`);
    }
  }
  return beats;
}

export function buildAlphaTex(score) {
  if (JSON.stringify(score.open_midi) !== JSON.stringify(OPEN_MIDI)) {
    fail(`score must use standard four-string bass tuning, got ${JSON.stringify(score.open_midi)}`);
  }
 if (!['stems', 'bass_remix', 'melody_bass'].includes(score.mode)) fail(`unsupported mode ${score.mode}`);
  if (!Array.isArray(score.bars) || score.bars.length === 0) fail('score has no bars');
  if (score.bars.length !== score.bar_count) fail('bar_count mismatch');

  const lines = [];
  lines.push(`\\title "${escapeAlphaTexString(score.title || 'Music2Bass')}"`);
  if (score.subtitle) lines.push(`\\subtitle "${escapeAlphaTexString(score.subtitle)}"`);
  lines.push(`\\tempo ${formatNumber(score.bpm)}`);
  lines.push(`\\ts ${score.time_signature_numerator} ${score.time_signature_denominator}`);
  lines.push(`\\tuning ${EXPECTED_TUNING_TEXT}`);
  lines.push('\\staff{score tabs}');
  lines.push('\\clef bass');
  const barStrings = [];
  for (const bar of score.bars) {
    const tokens = [];
    let cursor = 0;
    for (const event of bar.events) {
      const pieces = splitDuration(event.duration_ticks);
      if (event.kind === 'rest') {
        for (const piece of pieces) tokens.push(`:${3840 / piece} r`);
      } else if (event.kind === 'note') {
        const stringIndex = Number(event.string_index);
        if (!Number.isInteger(stringIndex) || stringIndex < 0 || stringIndex > 3) {
          fail(`invalid internal string_index ${event.string_index}`);
        }
        // alphaTex writes the highest string first: top line = G2 (internal index 3)
        // and bottom line = E1 (internal index 0). alphaTab's parsed Note.string numbering
        // is the opposite (G2=4, D2=3, A1=2, E1=1), which we assert after GP read-back.
        const alphaString = 4 - stringIndex;
        if (Number(event.fret) < 0 || Number(event.fret) > score.max_fret) {
          fail(`fret out of range in bar ${bar.index + 1}`);
        }
        for (let i = 0; i < pieces.length; i += 1) {
          const piece = pieces[i];
          const tieIn = Boolean(event.tie_from_prev || i > 0);
          const pitchToken = tieIn ? `-.${alphaString}` : `${Number(event.fret)}.${alphaString}`;
          tokens.push(`:${3840 / piece} ${pitchToken}`);
        }
      } else {
        fail(`unknown score event kind ${event.kind}`);
      }
      cursor += Number(event.duration_ticks);
    }
    if (cursor !== bar.length_ticks) {
      fail(`bar ${bar.index + 1} does not fill its length`);
    }
    barStrings.push(tokens.join(' '));
  }
  lines.push('.');
  lines.push(barStrings.join(' | ') + ' |');
  return lines.join('\n') + '\n';
}

function assert(condition, message) {
  if (!condition) fail(message);
}

function arraysEqual(a, b) {
  return a.length === b.length && a.every((value, index) => value === b[index]);
}

export function validateLoadedScore(loaded, score, expectedBeats) {
  const checks = [];
  const check = (name, condition, detail = '') => {
    checks.push({ name, ok: Boolean(condition), detail });
    if (!condition) fail(`GP read-back validation failed: ${name}${detail ? ` (${detail})` : ''}`);
  };

  check('one_track', loaded.tracks.length === 1, `got ${loaded.tracks.length}`);
  const track = loaded.tracks[0];
  const staves = track.staves;
  check('one_staff', staves.length === 1, `got ${staves.length}`);
  const staff = staves[0];
  check('four_strings', staff.tuning.length === 4, `got ${staff.tuning.join(',')}`);
  check(
    'standard_bass_tuning_high_to_low',
    arraysEqual(staff.tuning.map(Number), ALPHATAB_TUNING_HIGH_TO_LOW),
    `got ${JSON.stringify(staff.tuning)}`,
  );
  check('tab_enabled', staff.showTablature === true, String(staff.showTablature));
  check('standard_notation_enabled', staff.showStandardNotation === true, String(staff.showStandardNotation));
  check('not_percussion', staff.isPercussion === false, String(staff.isPercussion));
  check('bar_count', staff.bars.length === score.bars.length, `got ${staff.bars.length}`);
  check('master_bar_count', loaded.masterBars.length === score.bars.length, `got ${loaded.masterBars.length}`);
  check('tempo', Math.abs(Number(loaded.tempo) - Number(score.bpm)) < 0.011, `got ${loaded.tempo}, expected ${score.bpm}`);
  check('title', loaded.title === score.title, `got ${JSON.stringify(loaded.title)}`);

  for (let i = 0; i < loaded.masterBars.length; i += 1) {
    const mb = loaded.masterBars[i];
    check(
      `bar_${i + 1}_time_signature`,
      Number(mb.timeSignatureNumerator) === Number(score.time_signature_numerator) &&
        Number(mb.timeSignatureDenominator) === Number(score.time_signature_denominator),
      `got ${mb.timeSignatureNumerator}/${mb.timeSignatureDenominator}`,
    );
  }

  const actualBeats = [];
  for (let barIndex = 0; barIndex < staff.bars.length; barIndex += 1) {
    const bar = staff.bars[barIndex];
    check(`bar_${barIndex + 1}_one_voice`, bar.voices.length === 1, `got ${bar.voices.length}`);
    for (const beat of bar.voices[0].beats) {
      actualBeats.push({ barIndex, beat });
    }
  }
  check(
    'notated_beat_count',
    actualBeats.length === expectedBeats.length,
    `got ${actualBeats.length}, expected ${expectedBeats.length}`,
  );

  let pitchChecks = 0;
  for (let i = 0; i < expectedBeats.length; i += 1) {
    const expected = expectedBeats[i];
    const { barIndex, beat } = actualBeats[i];
    const duration = 3840 / Number(expected.duration_ticks);
    const label = `beat_${i + 1}`;
    check(`${label}_bar`, barIndex === expected.bar_index, `got bar index ${barIndex}`);
    check(`${label}_duration`, Number(beat.duration) === duration, `got ${beat.duration}`);
    check(`${label}_rest_flag`, Boolean(beat.isRest) === expected.is_rest, `got ${beat.isRest}`);
    if (expected.is_rest) {
      check(`${label}_rest_has_no_notes`, beat.notes.length === 0, `got ${beat.notes.length}`);
    } else {
      check(`${label}_single_note`, beat.notes.length === 1, `got ${beat.notes.length}`);
      const note = beat.notes[0];
      check(`${label}_fret`, Number(note.fret) === expected.fret, `got ${note.fret}, expected ${expected.fret}`);
      check(
        `${label}_alpha_string`,
        Number(note.string) === expected.string_index + 1,
        `got string ${note.string}, expected ${expected.string_index + 1}`,
      );
      check(`${label}_real_pitch`, Number(note.realValue) === expected.midi, `got ${note.realValue}, expected ${expected.midi}`);
      check(
        `${label}_tie_flag`,
        Boolean(note.isTieDestination) === expected.tie_destination,
        `got ${note.isTieDestination}, expected ${expected.tie_destination}`,
      );
      pitchChecks += 1;
    }
  }

  const expectedNoteBeats = expectedBeats.filter((b) => !b.is_rest);
  const actualAttackCount = expectedBeats.filter((e, i) => {
    if (e.is_rest) return false;
    return actualBeats[i].beat.notes.length === 1 && !actualBeats[i].beat.notes[0].isTieDestination;
  }).length;
  const expectedAttackCount = expectedNoteBeats.filter((b) => !b.tie_destination).length;
  check('note_attack_count', actualAttackCount === expectedAttackCount, `got ${actualAttackCount}, expected ${expectedAttackCount}`);
  check('logical_note_count_declared', Number(score.logical_note_count) === Number(score.note_count), 'score counters differ');

  return {
    validated: true,
    checks_count: checks.length,
    checks,
    track_count: loaded.tracks.length,
    staff_count: staves.length,
    string_count: staff.tuning.length,
    tuning_high_to_low: staff.tuning.map(Number),
    tuning_low_to_high: staff.tuning.map(Number).slice().reverse(),
    tuning_name: staff.stringTuning?.name || '',
    show_tablature: staff.showTablature,
    show_standard_notation: staff.showStandardNotation,
    tempo: Number(loaded.tempo),
    time_signature: [
      loaded.masterBars[0].timeSignatureNumerator,
      loaded.masterBars[0].timeSignatureDenominator,
    ],
    bar_count: staff.bars.length,
    notated_beat_count: actualBeats.length,
    note_attack_count: actualAttackCount,
    tied_note_beat_count: expectedNoteBeats.length - expectedAttackCount,
    pitch_string_fret_checks: pitchChecks,
    logical_note_count: Number(score.logical_note_count),
    source_note_count: Number(score.source_note_count ?? score.logical_note_count),
    track_name: track.name || '',
    title: loaded.title,
  };
}

export function exportAndValidate(score, outputPath) {
  const alphaTex = buildAlphaTex(score);
  const settings = new alphaTab.Settings();
  settings.core.fontDirectory = '';
  alphaTab.model.Score.resetIds();
  const parsed = alphaTab.importer.ScoreLoader.loadAlphaTex(alphaTex, settings);
  assert(parsed.tracks.length === 1, 'alphaTex must produce one track');
  parsed.title = score.title;
  parsed.subTitle = score.subtitle || '';
  parsed.tracks[0].name = score.track_name || 'Electric Bass';
  parsed.tracks[0].shortName = 'Bass';
  parsed.tracks[0].playbackInfo.program = 33;

  const exporter = new alphaTab.exporter.Gp7Exporter();
  const bytes = exporter.export(parsed, settings);
  assert(bytes instanceof Uint8Array, 'Gp7Exporter did not return bytes');
  assert(bytes.length > 100 && bytes[0] === 0x50 && bytes[1] === 0x4b, 'exported file is not a ZIP/GP container');
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  const tmpPath = `${outputPath}.tmp.gp`;
  fs.writeFileSync(tmpPath, bytes);
  fs.renameSync(tmpPath, outputPath);

  const reloadedBytes = new Uint8Array(fs.readFileSync(outputPath));
  const reloaded = alphaTab.importer.ScoreLoader.loadScoreFromBytes(reloadedBytes, settings);
  const expectedBeats = expandScoreBeats(score);
  const report = validateLoadedScore(reloaded, score, expectedBeats);
  report.alphatab_version = '1.9.0';
  report.file_bytes = bytes.length;
  report.zip_header = Array.from(bytes.slice(0, 4));
  report.alpha_tex = alphaTex;
  return report;
}

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    if (!key.startsWith('--')) fail(`unexpected argument ${key}`);
    const value = argv[i + 1];
    if (value === undefined) fail(`missing value for ${key}`);
    args[key.slice(2)] = value;
    i += 1;
  }
  return args;
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  const scorePath = args.score;
  const outPath = args.out;
  const reportPath = args.report;
  if (!scorePath || !outPath || !reportPath) {
    fail('usage: node scripts/gp_export.mjs --score score.json --out bass.gp --report gp_validation.json');
  }
  let report;
  try {
    const scoreText = fs.readFileSync(scorePath, 'utf8');
    const score = JSON.parse(scoreText);
    report = exportAndValidate(score, outPath);
    fs.writeFileSync(reportPath, JSON.stringify(report, null, 2), 'utf8');
    process.stdout.write(JSON.stringify({
      ok: true,
      out: outPath,
      report: reportPath,
      checks: report.checks_count,
      note_attack_count: report.note_attack_count,
    }) + '\n');
  } catch (error) {
    const shaped = {
      validated: false,
      error: error?.message || String(error),
      details: error?.details ?? null,
    };
    try {
      if (reportPath) fs.writeFileSync(reportPath, JSON.stringify(shaped, null, 2), 'utf8');
    } catch {
      // best effort diagnostic only
    }
    process.stderr.write(JSON.stringify(shaped) + '\n');
    process.exitCode = 1;
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  main();
}
