/**
 * REFERENCE ONLY. Not deployed, not run, not tested against any sheet.
 * Compare with the real OpenPoolBridge.gs before using. Never edit Code.gs for this.
 * Contract: docs/SHEET_CONTRACT.md
 *
 * Script properties: BRIDGE_SECRET, API_BASE_URL
 */
const SHEET_NAME = 'Copy of 4W'; // sandbox only
const SEND_WA_DISPATCH_ON_CLAIM = false;
const SEND_OPS_SCRAP_WA_ON_COMPLETE = false;

// Column letters. null = NOT CONFIRMED: fill in from the sandbox sheet's header row.
const COL = {
  Q: 'Q', S: 'S', T: 'T', U: 'U', STATION: 'AQ',
  JOB_REF: null, // must be a stable id, not the row number (rows move on sort/insert)
  AREA: null, DISTANCE_KM: null, BATTERY_CLASS: null, BATTERY_WEIGHT_KG: null, BATTERY_MODEL: null,
  CUSTOMER_NAME: null, CUSTOMER_PHONE: null, MAPS_URL: null,
};
const VEHICLE_CLASS = '4W';

function prop_(name) {
  const value = PropertiesService.getScriptProperties().getProperty(name);
  if (!value) throw new Error('Missing script property ' + name);
  return value;
}

function col_(key) {
  if (!COL[key]) throw new Error('Column not configured: ' + key);
  return COL[key].split('').reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0);
}

function reply_(body) {
  return ContentService.createTextOutput(JSON.stringify(body)).setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  const body = JSON.parse(e.postData.contents);
  if (body.secret !== prop_('BRIDGE_SECRET')) return reply_({ ok: false, code: 'UNAUTHORIZED' });
  if (body.action === 'claim') return reply_(claim_(body));
  if (body.action === 'fleet') return reply_({ ok: false, code: 'NOT_IMPLEMENTED' }); // needs the real fleet tab layout
  return reply_({ ok: false, code: 'UNKNOWN_ACTION' });
}

function claim_(body) {
  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const sheet = SpreadsheetApp.getActive().getSheetByName(SHEET_NAME);
    const refs = sheet.getRange(1, col_('JOB_REF'), sheet.getLastRow(), 1).getDisplayValues();
    const row = refs.findIndex((r) => r[0] === body.job_ref) + 1;
    if (!row) return { ok: false, code: 'NOT_FOUND' };
    const q = sheet.getRange(row, col_('Q')).getDisplayValue().trim();
    const s = sheet.getRange(row, col_('S')).getDisplayValue().trim();
    // Manual Col Q wins.
    if (q || s !== 'OPEN') return { ok: false, code: 'ALREADY_ASSIGNED' };
    // Cell by cell: R is a formula, and AA-AM / AO-AP must not be touched.
    ['Q', 'S', 'T', 'U'].forEach((key) => sheet.getRange(row, col_(key)).setValue(body.values[key]));
    return { ok: true };
  } finally {
    lock.releaseLock();
  }
}

/** Attach as an INSTALLABLE "on edit" trigger. Script writes do not fire it. */
function onOpenPoolEdit(e) {
  const sheet = e.range.getSheet();
  if (sheet.getName() !== SHEET_NAME) return;
  const watched = [col_('Q'), col_('S')];
  if (!watched.some((c) => c >= e.range.getColumn() && c <= e.range.getLastColumn())) return;
  for (let row = Math.max(2, e.range.getRow()); row <= e.range.getLastRow(); row++) {
    const read = (key) => sheet.getRange(row, col_(key)).getDisplayValue().trim();
    const q = read('Q');
    if (q) {
      send_('MANUAL_OVERRIDE', { job_ref: read('JOB_REF'), col_q: q });
    } else if (read('S') === 'OPEN') {
      send_('JOB_OPEN', {
        job_ref: read('JOB_REF'), station: read('STATION'), area: read('AREA'),
        distance_km: Number(read('DISTANCE_KM')), vehicle_class: VEHICLE_CLASS,
        battery_class: read('BATTERY_CLASS'), battery_weight_kg: Number(read('BATTERY_WEIGHT_KG')) || null,
        battery_model: read('BATTERY_MODEL'), customer_name: read('CUSTOMER_NAME'),
        customer_phone: read('CUSTOMER_PHONE').replace(/[^\d+]/g, ''), maps_url: read('MAPS_URL'), col_q: '',
      });
    }
  }
}

function send_(event, data) {
  const response = UrlFetchApp.fetch(prop_('API_BASE_URL') + '/api/bridge/webhook', {
    method: 'post',
    contentType: 'application/json',
    headers: { 'X-Bridge-Secret': prop_('BRIDGE_SECRET') },
    payload: JSON.stringify({ event: event, data: data }),
    muteHttpExceptions: true,
  });
  // Status code only: payloads contain customer data.
  if (response.getResponseCode() !== 200) console.error('webhook ' + event + ' -> ' + response.getResponseCode());
}
