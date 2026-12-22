import { describe, expect, it } from 'vitest';
import type { SocketState } from '../api';
import { connectionView } from './connection';
import { checkLabel, checkSubject } from './eligibility';
import { agoText } from './time';
import {
  BATTERY_WARNING, CATEGORY_TEXT, NOT_CLEARANCE_NOTE, REFUSAL_COPY, SAFETY_BANNER, SCORE_NOTE, TWELVE_LEAD_NOTE,
  categoryText, categoryTone, reasonText, resultAnnouncement,
} from './wording';

const sources = import.meta.glob<string>(['../**/*.ts', '../**/*.tsx', '!../**/*.test.*', '!../test/**'], { query: '?raw', import: 'default', eager: true });
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1');

describe('safety wording audit (static)', () => {
  it('scans a meaningful number of source files', () => {
    expect(Object.keys(sources).length).toBeGreaterThan(30);
  });

  it('never claims certification, approval, clearance or readiness for use', () => {
    // Built from fragments so this test file does not itself trip the repository claims gate.
    const parts: Array<[string, string]> = [['\\bcert', 'ified\\b'], ['compl', 'iant with'], ['\\bappr', 'oved\\b'], ['\\bcle', 'ared\\b'], ['clinical[- ]', 'grade'], ['production[- ]', 'ready']];
    const banned = parts.map(([a, b]) => new RegExp(a + b, 'i'));
    const hits: string[] = [];
    for (const [file, text] of Object.entries(sources)) for (const re of banned) if (re.test(strip(text))) hits.push(`${file}: ${re}`);
    expect(hits).toEqual([]);
  });

  it('never uses language that implies clearance ("normal", "all clear", "healthy")', () => {
    const hits: string[] = [];
    for (const [file, text] of Object.entries(sources)) {
      if (!/\.tsx$|wording\.ts$/.test(file)) continue;
      strip(text).split('\n').forEach((line, i) => { if (/\bnormal\b|\ball clear\b|\bhealthy\b/i.test(line)) hits.push(`${file}:${i + 1}: ${line.trim()}`); });
    }
    expect(hits).toEqual([]);
  });

  it('uses "diagnosis" only in the negated form "not a diagnosis"', () => {
    const hits: string[] = [];
    for (const [file, text] of Object.entries(sources)) {
      strip(text).split('\n').forEach((line, i) => { if (/\bdiagnos(is|ed|e)\b/i.test(line) && !/not a diagnosis/i.test(line)) hits.push(`${file}:${i + 1}: ${line.trim()}`); });
    }
    expect(hits).toEqual([]);
  });

  it('has the persistent banner, the battery-only warning, the 12-lead note and the score note', () => {
    const banner = [SAFETY_BANNER.heading, ...SAFETY_BANNER.lines].join(' ');
    expect(banner).toMatch(/not a licensed medical device/i);
    expect(banner).toMatch(/spot-check/i);
    expect(banner).toMatch(/clinician review is required/i);
    expect(banner).toMatch(/not for emergencies/i);
    expect(BATTERY_WARNING.heading).toMatch(/battery/i);
    expect(BATTERY_WARNING.text).toMatch(/never attach electrodes/i);
    expect(BATTERY_WARNING.text).toMatch(/laptop|USB|mains/i);
    expect(TWELVE_LEAD_NOTE).toMatch(/12-lead ECG/);
    expect(TWELVE_LEAD_NOTE).toMatch(/not a diagnosis/i);
    expect(NOT_CLEARANCE_NOTE).toMatch(/not a clearance/i);
    expect(SCORE_NOTE).toMatch(/uncalibrated/i);
    expect(SCORE_NOTE).toMatch(/not a probability/i);
  });

  it('knows exactly the six categories the backend sends, and no others', () => {
    expect(Object.keys(CATEGORY_TEXT).sort()).toEqual(
      ['INCONCLUSIVE', 'INCONCLUSIVE_HR_HIGH', 'INCONCLUSIVE_HR_LOW', 'POOR_RECORDING', 'POSSIBLE_AF', 'REGULAR_NO_AF'],
    );
  });

  it('refusal copy says that no rhythm result exists', () => {
    expect(REFUSAL_COPY.population_not_evaluated.body).toMatch(/no rhythm result/i);
  });
});

describe('categories and announcements', () => {
  it('uses the backend text when given, the table otherwise, and says so for an unknown category', () => {
    expect(categoryText({ category: 'POSSIBLE_AF', classification: 'From backend' })).toBe('From backend');
    expect(categoryText({ category: 'POOR_RECORDING' })).toBe(CATEGORY_TEXT.POOR_RECORDING);
    expect(categoryText({ category: 'SOMETHING_NEW' as never })).toBe('Result not recognised by this dashboard');
    expect(categoryText(null)).toBe('');
  });

  it('colour tone is styling only: unknown and missing categories get none', () => {
    expect(categoryTone('POSSIBLE_AF')).toBe('review');
    expect(categoryTone('REGULAR_NO_AF')).toBe('neutral');
    expect(categoryTone('POOR_RECORDING')).toBe('caution');
    expect(categoryTone(undefined)).toBe('none');
  });

  it('announces a result with its caveat, and announces nothing about a result that has no category', () => {
    expect(resultAnnouncement({ category: 'POSSIBLE_AF', heart_rate_bpm: 91.6 })).toMatch(/12-lead ECG.*about 92 beats/s);
    expect(resultAnnouncement({ category: 'REGULAR_NO_AF' })).toMatch(/not a clearance/i);
    expect(resultAnnouncement(null)).toMatch(/No result yet/);
    expect(resultAnnouncement({ status: 'not_analysed' } as never)).toMatch(/No result yet/);
  });
});

describe('connectionView: stale, disconnected and backend-down states', () => {
  const sock = (status: string, extra: Partial<SocketState> = {}) => ({ status, attempt: 0, ...extra }) as unknown as SocketState;
  const now = 100_000;

  it('live and fresh', () => {
    const v = connectionView(sock('live'), true, now - 2000, now);
    expect(v).toMatchObject({ kind: 'live', fresh: true, overlay: '' });
  });

  it('connected but no new data for longer than the stale limit is "stale", not live', () => {
    const v = connectionView(sock('live'), true, now - 11_000, now);
    expect(v.kind).toBe('stale');
    expect(v.fresh).toBe(false);
    expect(v.overlay).toBe('No new data');
    expect(v.label).toMatch(/no new ECG data/);
  });

  it('connected and never received anything is stale', () => {
    expect(connectionView(sock('live'), true, null, now).kind).toBe('stale');
  });

  it('socket reconnecting, auth failed or stopped is "disconnected"; a recent trace is still marked not-live by the label', () => {
    for (const s of ['reconnecting', 'auth_failed', 'stopped']) {
      const v = connectionView(sock(s), true, now - 1000, now);
      expect(v.kind).toBe('disconnected');
      expect(v.label).toMatch(/disconnected/i);
    }
    expect(connectionView(sock('reconnecting'), true, now - 60_000, now)).toMatchObject({ fresh: false, overlay: 'Stream disconnected' });
  });

  it('backend down wins over everything and is never fresh, even with recent data', () => {
    const v = connectionView(sock('live'), false, now - 500, now);
    expect(v).toMatchObject({ kind: 'backend_down', fresh: false, overlay: 'Backend unreachable' });
  });

  it('before the first connection it says connecting', () => {
    expect(connectionView(sock('idle'), true, null, now).kind).toBe('connecting');
  });

  it('the label text does not change while only the clock moves (it sits in a polite live region)', () => {
    const a = connectionView(sock('live'), true, now - 1000, now).label;
    const b = connectionView(sock('live'), true, now - 1000 + 3000, now + 3000).label;
    expect(a).toBe(b);
  });
});

describe('agoText', () => {
  it('formats whole seconds, minutes and hours; never negative; "never" without data', () => {
    expect(agoText(null, 5000)).toBe('never');
    expect(agoText(1000, 4000)).toBe('3 s ago');
    expect(agoText(0, 125_000)).toBe('2 min ago');
    expect(agoText(0, 2 * 3600_000 + 5000)).toBe('2 h ago');
    expect(agoText(10_000, 5000)).toBe('0 s ago');
  });
});

describe('UI eligibility pre-check (mirrors CONTRACTS C3)', () => {
  it('accepts 18..110 with no device or an unknown one (the server decides about unknown)', () => {
    for (const age of [18, 54, 110]) expect(checkSubject(age, 'none').ok).toBe(true);
    expect(checkSubject(40, 'unknown').ok).toBe(true);
  });
  it('refuses under 18, over 110, pacemaker and ICD, with a message and no rhythm wording', () => {
    const cases: Array<[number, 'none' | 'pacemaker' | 'icd', string]> = [[17, 'none', 'age_under_18'], [111, 'none', 'age_over_110'], [40, 'pacemaker', 'implanted_device'], [40, 'icd', 'implanted_device']];
    for (const [age, dev, reason] of cases) {
      const r = checkSubject(age, dev);
      expect(r.ok).toBe(false);
      if (!r.ok) { expect(r.reason).toBe(reason); expect(r.message).not.toMatch(/AF detected|regular rhythm|possible atrial/i); }
    }
  });
  it('rejects a missing, fractional or negative age as invalid input', () => {
    for (const age of [null, 40.5, -1]) expect(checkSubject(age, 'none')).toMatchObject({ ok: false, reason: 'age_invalid' });
  });
  it('the session label allows a pseudonym and rejects names with punctuation or more than 24 characters', () => {
    expect(checkLabel('')).toBeNull();
    expect(checkLabel('Bay 3_A-17')).toBeNull();
    expect(checkLabel('x'.repeat(24))).toBeNull();
    expect(checkLabel('x'.repeat(25))).toMatch(/at most 24/);
    expect(checkLabel("Jane O'Brien")).toMatch(/letters, digits/);
  });
});

describe('reason text', () => {
  it('explains a pacemaker-like spike pattern without claiming to have found a pacemaker', () => {
    const text = reasonText('pacing_like_spikes');
    expect(text).toMatch(/Ask again about an implanted device/);
    expect(text).not.toMatch(/detected|has a pacemaker/i);
  });
  it('shows other reason codes in plain words and nothing for a missing one', () => {
    expect(reasonText('strip_too_short')).toBe('strip too short');
    expect(reasonText(undefined)).toBe('');
  });
});
