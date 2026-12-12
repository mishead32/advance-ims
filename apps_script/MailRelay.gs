/**
 * Advance Inventory Management System (Bodyzone & SPA Kora) - email + Google backup helper (free, runs in YOUR Google account).
 *
 * 1. Emails: Render's free plan blocks normal email, so the app sends emails through here.
 * 2. Nightly backup: the app sends all stock data (saved to a Google Sheet) and every
 *    bill / register photo (saved to a Google Drive folder) - both in this Google account.
 *
 * Setup: see SETUP_GUIDE.txt, Part C. Run setupKey() once, then Deploy > Web app.
 */
var FOLDER_NAME = 'Advance Inventory Management System - Backup';
var SHEET_NAME = 'Advance Inventory Management System - Backup';

function setupKey() {
  // Run this ONCE. It creates a secret key and shows it in the log.
  var key = Utilities.getUuid();
  PropertiesService.getScriptProperties().setProperty('MAIL_KEY', key);
  rootFolder_(); // also asks for Drive permission now
  Logger.log('MAIL_WEBHOOK_KEY = ' + key);
}

function doPost(e) {
  try {
    var data = JSON.parse(e.postData.contents);
    var key = PropertiesService.getScriptProperties().getProperty('MAIL_KEY');
    if (!key || data.key !== key) return out_({ ok: false, error: 'wrong key' });
    var action = data.action || 'mail';
    if (action === 'mail') return out_(sendMail_(data));
    if (action === 'backup_sheet') return out_(backupSheet_(data.tabs || {}));
    if (action === 'backup_file') return out_(backupFile_(data));
    return out_({ ok: false, error: 'unknown action' });
  } catch (err) {
    return out_({ ok: false, error: String(err) });
  }
}

function sendMail_(data) {
  if (!data.to || !data.subject) return { ok: false, error: 'missing to/subject' };
  MailApp.sendEmail({ to: data.to, subject: data.subject, htmlBody: data.html || '', name: data.name || 'Advance Inventory Management System' });
  return { ok: true };
}

function rootFolder_() {
  var props = PropertiesService.getScriptProperties();
  var id = props.getProperty('FOLDER_ID');
  if (id) { try { var old = DriveApp.getFolderById(id); if (old.getName() !== FOLDER_NAME) old.setName(FOLDER_NAME); return old; } catch (e) {} }
  var f = DriveApp.createFolder(FOLDER_NAME);
  props.setProperty('FOLDER_ID', f.getId());
  return f;
}

function subFolder_(parent, name) {
  var it = parent.getFoldersByName(name);
  return it.hasNext() ? it.next() : parent.createFolder(name);
}

function backupSheet_(tabs) {
  var props = PropertiesService.getScriptProperties();
  var ss = null, id = props.getProperty('SHEET_ID');
  if (id) { try { ss = SpreadsheetApp.openById(id); } catch (e) { ss = null; } }
  if (!ss) {
    ss = SpreadsheetApp.create(SHEET_NAME);
    DriveApp.getFileById(ss.getId()).moveTo(rootFolder_());
    props.setProperty('SHEET_ID', ss.getId());
  }
  if (ss.getName() !== SHEET_NAME) ss.rename(SHEET_NAME);
  var names = Object.keys(tabs);
  names.forEach(function (name) {
    var rows = tabs[name];
    if (!rows || !rows.length) return;
    var width = rows.reduce(function (m, r) { return Math.max(m, r.length); }, 1);
    rows = rows.map(function (r) { while (r.length < width) r.push(''); return r; });
    var sh = ss.getSheetByName(name) || ss.insertSheet(name);
    sh.clear();
    sh.getRange(1, 1, rows.length, width).setValues(rows);
    sh.getRange(1, 1, 1, width).setFontWeight('bold').setBackground('#0f2a4a').setFontColor('#ffffff');
    sh.setFrozenRows(1);
    // colour the Status column on month tabs
    var head = rows[0], col = head.indexOf('Status');
    if (col >= 0 && rows.length > 1) {
      var bg = rows.slice(1).map(function (r) {
        var s = String(r[col]);
        return [s.indexOf('immediately') >= 0 ? '#fde2e2' : s.indexOf('month end') >= 0 ? '#fff4cc' : s === 'Sufficient' ? '#dcfce7' : '#ffffff'];
      });
      sh.getRange(2, col + 1, bg.length, 1).setBackgrounds(bg);
    }
  });
  var blank = ss.getSheetByName('Sheet1');
  if (blank && ss.getSheets().length > 1) ss.deleteSheet(blank);
  var info = ss.getSheetByName('About') || ss.insertSheet('About', 0);
  info.clear();
  info.getRange(1, 1, 3, 1).setValues([['Advance Inventory Management System (Bodyzone & SPA Kora) - automatic nightly backup. Do not edit: every tab is rewritten each night.'],
    ['Last backup: ' + Utilities.formatDate(new Date(), 'Asia/Kolkata', 'dd MMM yyyy hh:mm a')],
    ['Bills and register photos: Drive folder "' + FOLDER_NAME + '" > Uploads']]);
  return { ok: true, url: ss.getUrl() };
}

function backupFile_(d) {
  var folder = subFolder_(rootFolder_(), 'Uploads');
  (d.folder || []).forEach(function (n) { folder = subFolder_(folder, String(n)); });
  var existing = folder.getFilesByName(d.name);
  var file = existing.hasNext() ? existing.next()
    : folder.createFile(Utilities.newBlob(Utilities.base64Decode(d.b64), d.mime, d.name));
  return { ok: true, id: file.getId(), url: file.getUrl() };
}

function out_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}

/* ------------------------------------------------------------------
 * KEEP THE WEBSITE AWAKE (8 AM - 10 PM India time)
 * The free Render website sleeps after 15 minutes without visitors and then
 * takes ~1 minute to open. This pings it every 10 minutes during working hours.
 * Run setupKeepAwake() ONCE (choose it at the top, click Run, allow).
 * ------------------------------------------------------------------ */
var SITE_URL = 'https://gcs-advance-ims.onrender.com';

function setupKeepAwake() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'keepAwake') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('keepAwake').timeBased().everyMinutes(10).create();
  keepAwake();
  Logger.log('Keep-awake is ON: every 10 minutes, 8 AM - 10 PM India time.');
}

function keepAwake() {
  var hour = Number(Utilities.formatDate(new Date(), 'Asia/Kolkata', 'H'));
  if (hour < 8 || hour >= 22) return;  // let it sleep at night (saves Render free hours)
  try {
    UrlFetchApp.fetch(SITE_URL + '/health', { muteHttpExceptions: true, followRedirects: true });
  } catch (e) { /* the site may still be waking up - next ping will catch it */ }
}
