/**
 * GCS Advance IMS - email relay (free, sends from your own Gmail).
 * Render's free plan blocks normal email, so the app sends emails through this
 * small Google Apps Script instead. See the guide, Part D.
 */
function setupKey() {
  // Run this ONCE. It creates a secret key and shows it in the log.
  var key = Utilities.getUuid();
  PropertiesService.getScriptProperties().setProperty('MAIL_KEY', key);
  Logger.log('MAIL_WEBHOOK_KEY = ' + key);
}

function doPost(e) {
  try {
    var data = JSON.parse(e.postData.contents);
    var key = PropertiesService.getScriptProperties().getProperty('MAIL_KEY');
    if (!key || data.key !== key) return out_({ ok: false, error: 'wrong key' });
    if (!data.to || !data.subject) return out_({ ok: false, error: 'missing to/subject' });
    MailApp.sendEmail({ to: data.to, subject: data.subject, htmlBody: data.html || '', name: 'GCS Advance IMS' });
    return out_({ ok: true });
  } catch (err) {
    return out_({ ok: false, error: String(err) });
  }
}

function out_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
