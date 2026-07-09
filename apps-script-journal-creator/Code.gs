const DEBUG = false; // flip to false to silence logs
const LITERAL_CASE_INSENSITIVE = true; // ← set false for strict case

var orderIndex;
var keyOrders = {};

/************ FACT TABLE AND EXPORT CONFIG ************/
const FACT_SHEET = 'Journal_Lines';
const FACT_HEADERS = [
  'Period','Entity','Location','Employee',
  'Account','Class','Dept','Debit','Credit',
  'Description','ExternalId','RunId'
];
/************ EXPORT CONFIG ************/
const EXPORT_COLUMNS_DEFAULT = [
  'Period', 'Account', 'Debit', 'Credit', 'Description',
  'Employee', 'Entity', 'Location', 'Class'
];
// Folder name for CSV exports on Drive
const EXPORT_BASE_FOLDER = 'Payroll_JE_Builder_Exports';


/************ MENU ************/
function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('Journal Builder')
    .addItem('Step 1: Build from Square…', 'Build_Journal_From_Square_UI')
    //.addSeparator()
    //.addItem('Purge… choose RunId', 'Purge_RunId_')
    //
    //.addSeparator()
    .addItem('Step 2: Create JE sheets to check', 'Export_JE_By_Group_To_Sheets_Latest')
    .addItem('Step 3: Export to JE CSVs for QBO', 'Export_JE_By_Group_To_CSV_Latest')
    //.addSeparator()
    //.addItem('Export… choose RunId (Sheets)', 'Export_JE_By_Group_To_Sheets_Choose')
    //.addItem('Export… choose RunId (CSVs)', 'Export_JE_By_Group_To_CSV_Choose')
    .addSeparator()
    .addItem('Purge ALL Journal_Lines', 'Purge_All_JournalLines_')
    .addItem('Purge ALL JE export sheets', 'Purge_All_JE_Export_Sheets_')
    .addToUi();
}

/************ ENTRY POINT ************/

/** Open the modal dropdown picker */
function Build_Journal_From_Square_UI() {
  const names = listCandidateSheetNames_();
  const template = HtmlService.createTemplateFromFile('ChooseSheetDialog');
  template.sheetNamesJSON = JSON.stringify(names);
  const html = template.evaluate().setWidth(420).setHeight(280);
  SpreadsheetApp.getUi().showModalDialog(html, 'Build from Square');
}

function Build_Journal_From_Square(tabName) {
  // --- initialize globals used by your extractors ---
  orderIndex = 1;
  keyOrders = {};

  Purge_All_JournalLines_()

  const ui = SpreadsheetApp.getUi();

  // If no tab name was provided, prompt the user
  if (!tabName) {
    const resp = ui.prompt('Sheet name with Square report:', ui.ButtonSet.OK_CANCEL);
    if (resp.getSelectedButton() !== ui.Button.OK) { toast('Cancelled'); return null; }
    tabName = String(resp.getResponseText() || '').trim();
    if (!tabName) { ui.alert('No sheet name provided.'); return null; }
  }

  // Parse
  toast('Parsing Square… ' + tabName);
  const rows = processPayrollData(tabName) || [];
  if (!rows.length) { ui.alert('Parser returned 0 rows. Check headerRow/rowsPerEmployee.'); return null; }

  // Configs
  toast('Loading configs…');
  const cfg = loadAllConfigs_();

  // Derive period (yyyy-mm-dd) from rows + rules
  const period = derivePeriod_(rows, cfg.rules);

  // Build lines
  toast('Building lines…');
  const lines = buildJournalLinesFromProcessed_(rows, period, cfg) || [];
  if (!lines.length) { ui.alert('Built 0 lines. Likely a pattern/entity mapping issue.'); return null; }

  // Compute RunId and stamp
  const runId = computeRunId_(period, `${lines.length}:${Object.keys(lines[0]||{}).join('|')}`);
  lines.forEach(l => l.RunId = runId);

  // Write to fact sheet (replace any previous lines with same RunId)
  toast('Writing lines…');
  const fact = getOrCreateFactSheet_();
  removeByRunId_(fact, runId);
  appendLines_(fact, lines);

  // Validate balance
  toast('Validating…');
  validateBalanced_(fact, runId);

  // Done
  const msg = `OK • ${lines.length} lines for ${period}\nRunId: ${runId}`;
  toast('Done.');
  ui.alert(msg);
  return { lines: lines.length, runId, period, tabName };
}


/************ CONFIG LOADERS ************/
function loadAllConfigs_() {
  const ss = SpreadsheetApp.getActive();
  const loc = loadTable_(ss, 'Config_Locations');
  const acc = loadTable_(ss, 'Config_Accounts');
  const rules = loadKeyValue_(ss, 'Config_Rules');

  // Pre-compile regex patterns
  acc.forEach(r => {
    if ((r.PatternType||'').toLowerCase() === 'regex' && r.Pattern) {
      r._re = new RegExp(r.Pattern);
    }
  });

  // Build location matcher list
  const locations = loc.map(r => ({
    code: r.LocationCode,
    abbr: r.Abbr,
    type: (r.MatchType||'address').toLowerCase(),
    value: r.MatchValue,
    entity: r.Entity,
    classLoc: r.QBLocation,
    classLocIC: r.QBLocationIC,
    payingEntity: r.PayingEntity,
    icDueFrom: r.IC_DueFrom,
    icDueTo: r.IC_DueTo
  }));

  return { accounts: acc, locations, rules };
}

function loadTable_(ss, name) {
  const sh = ss.getSheetByName(name);
  if (!sh) return [];
  const rng = sh.getDataRange().getValues();
  const headers = rng[0].map(String);
  const out = [];
  for (let i=1;i<rng.length;i++){
    const row = {};
    for (let j=0;j<headers.length;j++){
      row[headers[j]] = rng[i][j];
    }
    if (Object.values(row).some(v => v!=='' && v!=null)) out.push(row);
  }
  return out;
}

function loadKeyValue_(ss, name) {
  const table = loadTable_(ss, name);
  const kv = {};
  table.forEach(r => kv[r.RuleName] = r.Value);
  return kv;
}

/************ PERIOD ************/
function derivePeriod_(processedRows, rules) {
  // Your processed rows have "Pay Date Range" like "08/01/2025 - 08/31/2025"
  const first = processedRows[0] || {};
  const range = first['Pay Date Range'] || '';
  if (!range) return Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
  const [, end] = range.split(' - ');
  const d = new Date(end);
  // Use last day of range (monthly JE)
  return Utilities.formatDate(d, Session.getScriptTimeZone(), 'yyyy-MM-dd');
}

/************ LOCATION RESOLUTION ************/
function resolveLocation_(workAddress, cfg) {
  for (const r of cfg.locations) {
    if (r.type === 'address' && workAddress === r.value) return r;
    if (r.type === 'regex' && new RegExp(r.value).test(workAddress||'')) return r;
  }
  return null;
}

/************ LINE BUILDING ************/
function buildJournalLinesFromProcessed_(rows, period, cfg) {
  const lines = [];

  // keys we never post as lines
  // const skipKeys = new Set([
  //   'Name', 'Work Address', 'Pay Date Range',
  //   'Hours: Regular', 'Pay: Regular', 'Pay: Total', 'Hours: Overtime', 'Pay: Overtime', 'Pay: Additional', 'Pay: Tips already paid',
  //   'Employee Taxes: EE Fed. Income', 'Employee Taxes: EE Soc. Security', 'Employee Taxes: EE Medicare', 'Employee Taxes: EE AZ State Income Tax', 'Employee Taxes: Total', //we only use EE in (EE+ER) total
  //   'Employer Taxes: Total', // we use ER tax components
  //   'EE Benefits Deductions: Total', 'EE Benefits Deductions: Total Medical', 'EE Benefits Deductions: Total Retirement', // we break down by supplier and omit totals
  //   'ER Benefits Contributions: Total', 'ER Benefits Contributions: Total Medical', // we break down by supplier and omit totals
  //   'Total EE+ER Taxes', 'Total EE+ER Health', 'Total EE+ER Retirement' // computed rollups — we’ll not use them
  // ]);

  const dedSuppliers = supplierNamesWithFlavor_(cfg.accounts, 'DED');

  rows.forEach(emp => {
    const locInfo   = resolveLocation_(emp['Work Address'], cfg) || {};
    const postEntity = postingEntityFor_(locInfo, cfg);

    // 1) Generic config-driven postings for everything *except* the raw health benefit keys
    Object.keys(emp).forEach(key => {
      let val = Number(emp[key] || 0);
      if (!val) return;

      // Skip the detailed health benefit rows that we want to handle via supplier aggregates
      if (/^EE Benefits Deductions:/.test(key) || /^ER Benefits Contributions:/.test(key)) {
        return;
      }

      // Skip Deductions ONLY if they belong to a supplier that has :DED config
      if (/^Deductions:\s+/.test(key) && dedSuppliers.length) {
        const keyLower = key.toLowerCase();
        const matchedDedSupplier = dedSuppliers.some(sup =>
          keyLower.indexOf(sup.toLowerCase()) >= 0
        );
        if (matchedDedSupplier) {
          // Let supplier DED logic handle this; do not post via generic config
          return;
        }
      }

      // Special handling: Deductions: Total → only non-supplier portion
      if (/^Deductions:\s*Total/i.test(key)) {
        val = computeNonSupplierDeductions_(emp, dedSuppliers);
        if (!val) return;  // nothing left once suppliers are peeled off
      }

      postByConfigKey_({
        emp, key, value: val,
        period, cfg, locInfo, postEntity, lines,
        excludeSuppliers: true
      });
    });

    // 2) Supplier-based health posting (EE/ER/EE+ER per vendor) using the SAME postByConfigKey_ engine
    postSupplierBenefitsForEmp_({
      emp,
      locInfo,
      postEntity,
      period,
      cfg,
      lines
    });
  });

  return lines;
}


function postByConfigKey_({ emp, key, value, period, cfg, locInfo, postEntity, lines, excludeSuppliers }) {
  if (!value) return;

  const row = findConfigForKey_(cfg.accounts, postEntity, key, excludeSuppliers);
  if (!row) return;

  const payingEntity = String(cfg.rules.PayingEntity || 'WHBC');
  const isPaying = String(postEntity) === payingEntity;

  const empName = String(emp['Name'] || '');
  const { first, last } = employeeNameParts_(empName);

  const locAcct = accountFromTemplate_(row.Location_Account, emp, key, locInfo, postEntity);
  const icDebit = accountFromTemplate_(row.IC_Debit_Account, emp, key, locInfo, postEntity);
  const icCredit= accountFromTemplate_(row.IC_Credit_Account, emp, key, locInfo, postEntity);

  const side = String(row.Location_Side || '').trim().toLowerCase();
  const description = descriptionFromTemplate_(row.Description_Template, empName, key, locInfo.code);

  if(icDebit == 'Due from Sudhalle, LLC: Payroll Advances'){
    Logger.log("isPaying = ", isPaying, "; payingEntity = ", payingEntity, "; postEntity = ", postEntity);
  }

  // 1) Location line (only if account provided)
  if (locAcct) {
    pushLineBase_(lines, {
      period, 
      entity: postEntity, locInfo,
      account: locAcct,
      locationOrClass: locInfo.classLoc || '',
      debit:  side === 'debit'  ? Math.abs(value) : 0,
      credit: side === 'credit' ? Math.abs(value) : 0,
      description,
      employee: empName
    });
  }

  // 2) IC mirror
  if (!isPaying) {
    
    if(icDebit){
      // Debit Due-from on paying entity
      pushLineBase_(lines, {
        period, 
        entity: payingEntity,
        locationOrClass: locInfo.classLocIC || '',
        account: icDebit,
        debit: Math.abs(value),
        credit: 0,
        description,
        employee: empName
      });
    }
    if(icCredit){
      // Credit clearing/liability on paying entity
      pushLineBase_(lines, {
        period, 
        entity: payingEntity,
        locationOrClass: locInfo.classLocIC || '',
        account: icCredit,
        debit: 0,
        credit: Math.abs(value),
        description,
        employee: empName
      });
    }

  }
}


//***. HELPERS */
function postSupplierBenefitsForEmp_({ emp, locInfo, postEntity, period, cfg, lines }) {

  let supplierLines = []

  // All supplier-config rows
  const supplierRows = cfg.accounts.filter(r =>
    String(r.Type || '').toUpperCase() === 'SUPPLIER'
  );
  if (!supplierRows.length) return;

  // Cache to avoid recalculating sums for the same supplier
  const sumsCache = {}; // { [supplierName]: { ee, er, total } }

  supplierRows.forEach(row => {
    const pat = String(row.Pattern || '').trim();
    if (!pat) return;

    // Expect patterns like: SUPPLIER:Aetna:EE, SUPPLIER:Aetna:ER, SUPPLIER:Aetna:TOTAL
    const m = /^SUPPLIER:([^:]+):(EE|ER|EE\+ER|DED|EE\+ER\+DED)$/i.exec(pat);
    if (!m) return;

    const supplier = m[1].trim();      // "Aetna"
    const flavor   = m[2].toUpperCase(); // EE | ER | EE+ER | DED | EE+ER+DED
    console.log(flavor)

    if (!sumsCache[supplier]) {
      sumsCache[supplier] = sumBenefitsForSupplier_(emp, supplier);
    }
    const sums = sumsCache[supplier];

    let value = 0;
    if (flavor === 'EE')     value = sums.ee;
    else if (flavor === 'ER')     value = sums.er;
    else if (flavor === 'DED')     value = sums.ded;
    else if (flavor === 'EE+ER')  value = sums.total;
    else if (flavor === 'EE+ER+DED')  value = sums.grandTotal;

    if (!value) return; // nothing to post for this supplier+flavor

    console.log("posting for " + supplier + ":" + flavor + " " + value)

    // Use the full pattern as the key so findConfigForKey_ can match literal Pattern
    postByConfigKey_({
      emp,
      key: pat,
      value,
      period,
      cfg,
      locInfo,
      postEntity,
      lines: supplierLines,
      excludeSuppliers: false
    });
  });
  
  // remove duplicates from supplierLines
  supplierLines = uniqueMaps(supplierLines);
  supplierLines.forEach(line => {
    lines.push(line);
  });
}

function uniqueMaps(arr) {
  const seen = new Set();
  const out = [];

  arr.forEach(obj => {
    // Use JSON.stringify to build a uniqueness key
    const key = JSON.stringify(obj);
    if (!seen.has(key)) {
      seen.add(key);
      out.push(obj);
    }
  });

  return out;
}


function sumBenefitsForSupplier_(emp, supplier) {
  const token = supplier.trim();
  if (!token) return { ee: 0, er: 0, ded: 0, total: 0 };

  const esc = escapeRegex_(token);

  const eeRe  = new RegExp('^EE Benefits Deductions:.*' + esc + '.*$');
  const erRe  = new RegExp('^ER Benefits Contributions:.*' + esc + '.*$');
  const dedRe = new RegExp('^Deductions:\\s+.*' + esc + '.*$'); // NEW

  let ee = 0, er = 0, ded = 0;

  Object.keys(emp).forEach(k => {
    const v = Number(emp[k] || 0);
    if (!v) return;
    if (eeRe.test(k))  ee  += v;
    if (erRe.test(k))  er  += v;
    if (dedRe.test(k)) ded += v;   // post-tax Colonial deductions
  });

  return {
    ee,
    er,
    total: ee + er,
    ded,
    grandTotal: ee + er + ded
  };
}

/**
 * Sum all "Deductions:" rows for an employee that are *not* tied
 * to a supplier with DED flavor (SUPPLIER:Name:DED in Config_Accounts).
 *
 * @param {Object} emp  – one employee's processed row
 * @param {Object} cfg  – full config from loadAllConfigs_()
 * @return {number} non-supplier deduction total
 */
function computeNonSupplierDeductions_(emp, dedSuppliers) {

  const tokensLower = (dedSuppliers || []).map(t => t.toLowerCase());

  let total = 0;
  Object.keys(emp).forEach(k => {
    if (!/^Deductions:\s/.test(k)) return;
    const v = Number(emp[k] || 0);
    if (!v) return;

    const keyLower = k.toLowerCase();
    if(keyLower === 'deductions: total') return
    const isSupplierDed = tokensLower.some(tok => keyLower.indexOf(tok) !== -1);
    if (isSupplierDed) return; // skip Guideline / Colonial etc that have DED flavor

    total += v;
  });

  return total;
}

function supplierNamesWithFlavor_(accounts, flavor) {
  const FL = String(flavor || '').toUpperCase();
  const names = new Set();
  accounts.forEach(r => {
    if (String(r.Type || '').toUpperCase() !== 'SUPPLIER') return;
    const pat = String(r.Pattern || '').trim();
    const m = /^SUPPLIER:([^:]+):([A-Z]+)$/i.exec(pat);
    if (!m) return;
    const supplier = m[1].trim();
    const fl = m[2].toUpperCase();
    if (fl === FL && supplier) names.add(supplier);
  });
  return Array.from(names);
}

function getSupplierTokens_(cfg) {
  // All active SUPPLIER rows → grab the supplier token from Pattern "SUPPLIER:Colonial:EE"
  const tokens = new Set();
  cfg.accounts.forEach(r => {
    if (String(r.Type || '').toUpperCase() !== 'SUPPLIER') return;
    const pat = String(r.Pattern || '').trim();
    const m = /^SUPPLIER:([^:]+):(EE|ER|TOTAL)$/i.exec(pat);
    if (m && m[1]) tokens.add(m[1].trim());
  });
  return Array.from(tokens); // e.g. ['Aetna','Guardian','EMI','Colonial']
}

function keyHasSupplierToken_(key, supplierTokens) {
  const lower = String(key || '').toLowerCase();
  return supplierTokens.some(tok => lower.indexOf(String(tok).toLowerCase()) >= 0);
}

function escapeRegex_(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function normalize_(s) {
  return String(s || '')
    .replace(/\u200B/g, '')      // zero-width space
    .replace(/\r/g, '')          // CR
    .trim()
    .replace(/\s+/g, ' ');       // collapse whitespace
}

function safeRegex_(pat) {
  try {
    return new RegExp(pat);
  } catch (e) {
    Logger.log('[Config.RegexError] pattern="%s" err="%s"', pat, e && e.message);
    return null;
  }
}

function employeeNameParts_(full) {
  const s = String(full || '').trim();
  // Handles "Last, First M." and "First Last"
  const comma = s.indexOf(',');
  if (comma >= 0) {
    const last = s.slice(0, comma).trim();
    const rest = s.slice(comma + 1).trim().replace(/\.+$/,'');
    const tokens = rest.split(/\s+/);
    const first = tokens[0] || '';
    return { full: s, first, last };
  } else {
    const tokens = s.split(/\s+/);
    const first = tokens[0] || '';
    const last  = tokens.slice(1).join(' ') || '';
    return { full: s, first, last };
  }
}

function descriptionFromTemplate_(tpl, empName, key, locCode){
  const m = String(tpl||'').trim() || key;
  return m.replace('{Employee}', empName)
          .replace('{Key}', key)
          .replace('{Location}', locCode || '');
}

function accountFromTemplate_(tmpl, emp, key, locInfo, entity) {
  if (!tmpl) return '';
  let s = String(tmpl);

  const name = String(emp['Name'] || '');
  const parts = name.split(/[,\s]+/).filter(Boolean);
  const last = parts[0] || '';
  const first = parts[1] || '';
  const loc = locInfo?.code || '';
  const ent = entity || '';

  return s
    .replace(/\{Name\}/g, name)
    .replace(/\{First\}/g, first)
    .replace(/\{Last\}/g, last)
    .replace(/\{Entity\}/g, ent)
    .replace(/\{Location\}/g, loc)
    .replace(/\{Key\}/g, key);
}


function patternSpecificity_(patRaw, pt) {
  if (pt === 'literal') {
    const L = normalize_(patRaw).length;
    return Math.min(50, Math.floor(L/2)); // longer literal = more specific
  }
  // regex heuristics
  let s = 0;
  const p = String(patRaw||'');
  if (/^\^/.test(p)) s += 10;
  if (/\$/.test(p)) s += 10;
  const wild = (p.match(/\.\*/g)||[]).length;
  s += Math.max(0, 30 - wild*10);               // penalize .*
  const alts = (p.match(/\|/g)||[]).length;
  s += Math.min(20, alts*5);                     // small boost for alternation
  s += Math.min(20, Math.floor(normalize_(p).length/10)); // length bonus

  // ultra-broad catch-alls → near-zero specificity
  if (/^\^Deductions:\\s\.\*\$$/i.test(p) || /^\^Deductions:\s\.\*\$$/i.test(p)) s = 1;
  return s;
}

function findConfigForKey_(accounts, entity, key, excludeSuppliers) {
  const ent    = normalize_(entity);
  const keyNorm = normalize_(key);
  const keyCI   = keyNorm.toLowerCase();
  const candidates = [];
  let limitType = null;
  if (/^EE Benefits Deductions:/.test(key) || /^ER Benefits Contributions:/.test(key)) {
      limitType = "SUPPLIER";
  }

  accounts.forEach(r => {

    // ⬇️ NEW: ignore supplier rows in the per-key path
    if (limitType && String(r.Type || '').toUpperCase() != limitType) return;

    const targetEnt = normalize_(r.Entity || '*');
    const pt    = String(r.PatternType || 'literal').trim().toLowerCase();
    const patRaw  = String(r.Pattern || '');
    const patNorm = normalize_(patRaw);
    let match = false;

    if (pt === 'literal') {
      match = patNorm && (LITERAL_CASE_INSENSITIVE
        ? patNorm.toLowerCase() === keyCI
        : patNorm === keyNorm);
    } else if (pt === 'regex') {
      const re = safeRegex_(patRaw);
      if (re) match = re.test(key);
    }

    if (!match) return;

    // 🔴 NEW: enforce entity scoping
    // Only consider rows where Entity matches the posting entity or is a wildcard
    //   - exact match
    //   - '*' (global)
    //   - blank (treated like global)
    const entityMatches =
      targetEnt === ent ||
      targetEnt === '*' ||
      targetEnt === '';

    if (!entityMatches) return;

    const entityScore = (targetEnt === ent ? 200 : 100); // exact > wildcard
    const typeScore   = (pt === 'literal' ? 80 : 40);
    const specScore   = patternSpecificity_(patRaw, pt);
    const prioScore   = Number(r.Priority || 0);
    const score = entityScore + typeScore + specScore + prioScore;

    candidates.push({ row: r, score });
  });

  candidates.sort((a, b) => b.score - a.score);
  return candidates.length ? candidates[0].row : null;
}

function pushLineBase_(arr, { period, entity, locationOrClass, account, debit=0, credit=0, description='', employee='' }) {
  arr.push({
    Period:  period,
    Entity:  entity,
    Location: locationOrClass,
    Account: account,
    Debit:   debit || '',
    Credit:  credit || '',
    Description:    description,
    Employee: employee,   // ← keep on the fact sheet
    Dept:    ''
  });
}


/************ ACCOUNT MATCHING ************/


function preferredRowForEntity_(candidates, entity) {
  const e = String(entity || '').trim();
  // 1) exact entity match
  let row = candidates.find(r => String(r.Entity||'').trim() === e);
  if (row) return row;
  // 2) wildcard
  row = candidates.find(r => String(r.Entity||'').trim() === '*');
  if (row) return row;
  // 3) no entity specified on the row
  return candidates.find(r => !String(r.Entity||'').trim()) || candidates[0] || null;
}

function postingEntityFor_(locInfo, cfg) {
  const mode = String(cfg.rules.IntercompanyMode||'single-entity').toLowerCase();
  if (mode === 'mirror-entities') {
    // post expenses to the location's legal entity
    return locInfo.entity || cfg.rules.PayingEntity;
  }
  // single-entity: everything on PayingEntity (WHBC)
  return cfg.rules.PayingEntity;
}

function pickAccountFromRow_(row, side, eeOrErHint) {
  if (!row) return null;
  const SIDE = String(side||'').toLowerCase();
  const HINT = String(eeOrErHint||'').toUpperCase(); // 'EE' or 'ER' or ''

  // Preference order depends on what we’re doing:
  // - For CREDIT lines (deductions/refunds): prefer Liability; otherwise allow expense to be credited (e.g., Colonial EE).
  // - For DEBIT lines (company cost/reimb): prefer ER_Expense; fallback to EE_Expense or Offset.
  if (SIDE === 'credit') {
    return row.Liability || (HINT==='EE' ? row.EE_Expense : null) || row.Offset || row.EE_Expense || row.ER_Expense || null;
  } else { // debit
    return (HINT==='ER' ? row.ER_Expense : null) || row.ER_Expense || row.EE_Expense || row.Offset || null;
  }
}


/************ FACT TABLE UTILS (header-based; no A1s) ************/
function getOrCreateFactSheet_() {
  const ss = SpreadsheetApp.getActive();
  let sh = ss.getSheetByName(FACT_SHEET);
  if (!sh) {
    sh = ss.insertSheet(FACT_SHEET);
  }

  const haveRows = sh.getLastRow() >= 1;
  const haveCols = sh.getLastColumn() >= 1;

  // If the sheet is empty or header row is missing, write full header row
  if (!haveRows || !haveCols) {
    sh.clear();
    sh.getRange(1, 1, 1, FACT_HEADERS.length).setValues([FACT_HEADERS]);
    sh.setFrozenRows(1);
    return sh;
  }

  // Safely read existing headers (guarding against blank first row)
  const headerWidth = Math.max(1, sh.getLastColumn());
  const existing = sh.getRange(1, 1, 1, headerWidth).getValues()[0].filter(h => h !== '');

  if (existing.length === 0) {
    sh.getRange(1, 1, 1, FACT_HEADERS.length).setValues([FACT_HEADERS]);
    sh.setFrozenRows(1);
    return sh;
  }

  // Upsert any missing headers
  const merged = Array.from(new Set(existing.concat(FACT_HEADERS)));
  if (merged.length !== existing.length) {
    sh.getRange(1, 1, 1, merged.length).setValues([merged]);
  }
  sh.setFrozenRows(1);
  return sh;
}

function headerIndexMap_(sh) {
  const headers = sh.getRange(1,1,1,sh.getLastColumn()).getValues()[0];
  const map = {};
  headers.forEach((h,i)=>map[h]=i+1);
  return map;
}

function appendLines_(sh, objs) {
  if (!objs || !objs.length) return;
  const idx = headerIndexMap_(sh);
  const headers = Object.keys(idx).sort((a,b)=>idx[a]-idx[b]);
  const rows = objs.map(o => headers.map(h => o[h] ?? ''));
  sh.getRange(sh.getLastRow()+1, 1, rows.length, headers.length).setValues(rows);
}

function validateBalanced_(sh, runId) {
  const idx = headerIndexMap_(sh);
  const last = sh.getLastRow();
  if (last < 2) return;
  const all = sh.getRange(2,1,last-1,sh.getLastColumn()).getValues();
  const runCol = idx['RunId']-1, drCol=idx['Debit']-1, crCol=idx['Credit']-1;
  let dr=0, cr=0;
  all.forEach(r => {
    if (r[runCol]===runId) { dr += Number(r[drCol]||0); cr += Number(r[crCol]||0); }
  });
  if (Math.abs(dr-cr) > 0.01) {
    throw new Error(`Debits (${dr.toFixed(2)}) != Credits (${cr.toFixed(2)}) for RunId ${runId}`);
  }
}

/************ RUN ID ************/
function computeRunId_(period, salt='') {
  const now = new Date();
  const nonce = now.getTime().toString(36); // milliseconds since epoch in base36
  const raw = `${period}:${salt}:${nonce}`;
  const hash = Utilities.base64EncodeWebSafe(
    Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_1, raw)
  );
  return `${period}_${hash.substring(0,8)}`;
}


/************ EXTRACT DATA FROM SQUARE REPORT - CODE FROM JOURNAL CREATOR V1 *************/

function processPayrollData(sheetName) {
  //console.log("Processing sheet: " + sheetName);
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName(sheetName);
  var data = sheet.getDataRange().getValues();

  var headerRow = 8; // number of rows to exclude above report data
  var processedData = [];
  var rowsPerEmployee = 15; // number of rows of data per employee, including spacer row

  for (var i = headerRow; i < data.length; i += rowsPerEmployee) {
    var employeeBlock = data.slice(i, i + rowsPerEmployee - 1); // -1 to skip the spacer row
    const employeeInfo = getEmployeeInfo(employeeBlock);
    const employeeEarnings = getEmployeeEarnings(employeeBlock);
    var employeeDataMap = { ...employeeInfo, ...employeeEarnings };

    // Process each of the six dynamic subblocks
    var subblockStartRow = 1; // Assuming 2nd row (index 1) in the employee block
    var subblockEndRow = 13;  // Assuming 13th row (index 12) in the employee block
    for (var col = 4; col <= 14; col += 2) { // Iterate through each subblock
      var subblock = getDynamicSubblockData(employeeBlock, col, col + 1, subblockStartRow, subblockEndRow);
      employeeDataMap = { ...employeeDataMap, ...subblock };
    }

    // add some calculated summary values
    employeeDataMap['Total EE+ER Taxes'] = employeeDataMap['Employee Taxes: Total'] + employeeDataMap['Employer Taxes: Total']
    employeeDataMap['Total EE+ER Health'] = employeeDataMap['EE Benefits Deductions: Total Medical'] + employeeDataMap['ER Benefits Contributions: Total Medical']
    employeeDataMap['Total EE+ER Retirement'] = employeeDataMap['EE Benefits Deductions: Total Retirement'] + employeeDataMap['ER Benefits Contributions: Total Retirement']
    
    employeeDataMap['Net Pay'] = employeeBlock[13][16]
    employeeDataMap['Net Pay + Total Taxes'] = employeeDataMap['Total EE+ER Taxes'] + employeeDataMap['Net Pay'] // for IC JEs

    processedData.push(employeeDataMap);
  }

  // Return the processed data array
  return processedData ;
}

function getEmployeeInfo(employeeBlock){
  // Initialize a map to store the employee's data
  var employeeInfo = {};
  
  // Extract the employee's name (assuming it's always in the first row)
  var name = employeeBlock[0][0]; // First cell of the first row
  employeeInfo['Name'] = name;

  // Extract pay range dates (assuming they are in the 3rd and 4th rows)
  var payRangeStart = employeeBlock[2][0].split('From: ')[1]; // Assuming format "From: M/D/YY"
  var payRangeEnd = employeeBlock[3][0].split('To: ')[1]; // Assuming format "To: M/D/YY"
  employeeInfo['Pay Date Range'] = formatDateString(payRangeStart) + " - " + formatDateString(payRangeEnd);

  // Extract the current work address (assuming it's in the 7th row)
  var address = employeeBlock[6][0].split('Current Work Address ')[1]; // Assuming format "Current Work Address ..."
  employeeInfo['Work Address'] = address
  employeeInfo['Work Location'] = lookupSite(address);

  Object.keys(employeeInfo).forEach(function(key) {
    if (!keyOrders[key]) { // Assign order only if not already assigned
      keyOrders[key] = orderIndex++;
    }
  });
  
  return employeeInfo;
}

function getEmployeeEarnings(employeeBlock) {
  // TODO this is directly used from v1 where wages, etc were hard coded and then deduction and contributions where detected
  // therefore there are still values here that would been to be changed in the code if e.g. the square payroll export format changes
  // in the future, we can move the hard coded values here into the config and use them here to detect

  // Initialize a map to store the employee's data
  var employeeEarnings = {};

  // Define the range for the second subblock
  var subblockStartRow = 2; // Assuming 2nd row (index 1) in the employee block
  var subblockEndRow = 13;  // include Total row as the last row
  var subblockStartCol = 2; // Assuming 2nd column (index 1)
  var subblockEndCol = 3;   // Assuming 4th column (index 3)

  // Process the second subblock
  for (var i = subblockStartRow; i <= subblockEndRow; i++) {
    var row = employeeBlock[i];
    
    // Extract the row label (e.g., "Regular", "Overtime")
    var rowLabel = row[subblockStartCol - 1]; // Adjust index if necessary

    // Skip rows without a label or if it's a header row
    if (!rowLabel || rowLabel.trim() === '' || rowLabel.trim() === 'Earnings') {
      continue;
    }

    // Normalize the row label
    var normalizedRowLabel = rowLabel.trim()//.toLowerCase();

    // Iterate through the columns "Hours" and "Pay"
    for (var j = subblockStartCol; j <= subblockEndCol; j++) {
      var colHeader = employeeBlock[subblockStartRow - 1][j]; // Column header (e.g., "Hours", "Pay")
      var value = row[j]; // Value in the current cell

      // Normalize the column header
      var normalizedColHeader = colHeader.trim()//.toLowerCase();

      // Construct the key (e.g., "Hours: Regular", "Pay: Overtime")
      var key = normalizedColHeader + ': ' + normalizedRowLabel;

      // Add the key-value pair to the employeeDataMap
      employeeEarnings[key] = value;
    }
  }
  employeeEarnings['Contractor Pay'] = employeeEarnings['Pay: Contractor hours'] + employeeEarnings['Pay: Contractor amount']
  employeeEarnings['Total Wages'] = employeeEarnings['Pay: Total'] - employeeEarnings['Pay: Paycheck tips'] - employeeEarnings['Pay: Tips already paid'] - employeeEarnings['Contractor Pay'];
  

  Object.keys(employeeEarnings).forEach(function(key) {
    if (!keyOrders[key]) { // Assign order only if not already assigned
      keyOrders[key] = orderIndex++;
    }
  });

  return employeeEarnings;
}

function getDynamicSubblockData(employeeBlock, startCol, endCol, startRow, endRow) {
  var subblockData = {};
  // Extract the header name (e.g., "Employee Taxes")
  var headerName = employeeBlock[startRow][startCol]; // Assuming header is in the first row of the subblock
  var retirement = 0

  for (var i = startRow + 1; i <= endRow; i++) {
    var row = employeeBlock[i];
    var key = row[startCol]; // Extract the key from the current row
    var value = row[startCol + 1]; // Extract the value from the next column

    // Check if the row is not empty
    if (key && key.trim() !== '') {
      // Normalize the key
      var normalizedKey = headerName.trim() + ': ' + key.trim();
      // Add the key-value pair to the subblockData
      subblockData[normalizedKey] = value;
      if(key.includes('Guideline'))
        retirement += value
    } else if(value && i == endRow){
      subblockData[headerName + ": Total"] = value
    }
  }

  if(headerName.includes("Benefits")){
    subblockData[headerName + ": Total Retirement"] = retirement
    subblockData[headerName + ": Total Medical"] = subblockData[headerName + ": Total"] - retirement
  }

  Object.keys(subblockData).forEach(function(key) {
    if (!keyOrders[key]) { // Assign order only if not already assigned
      keyOrders[key] = orderIndex++;
    }
  });

  return subblockData;
}

function formatDateString(dateString) {
    // Split the date string into parts
    var parts = dateString.split('/');

    // Pad the month and day parts with leading zeros if necessary
    var month = parts[0].padStart(2, '0');
    var day = parts[1].padStart(2, '0');
    var year = parts[2];

    // Handle 2-digit year (assuming 20xx)
    if (year.length === 2) {
        year = '20' + year;
    }

    // Combine the parts back into a formatted date string
    var formattedDate = month + '/' + day + '/' + year;
    return formattedDate;
}

function formatDateForQBO_(d) {
  if (!d) return '';
  const dt = (d instanceof Date) ? d : new Date(d);
  const m = dt.getMonth() + 1;
  const day = dt.getDate();
  const y = dt.getFullYear();
  return `${m}/${day}/${y}`;   // QBO-approved M/D/YYYY
}


function lookupSite(address){
  var siteMap = {
    '2125 N 24th St, Phoenix, AZ 85008': 'Phoenix',
    '4025 E Chandler Blvd, Phoenix, AZ 85048': 'Sudhalle',
    '6396 Lear Ln, Prescott, AZ 86301': 'Prescott',
    '12650 N Tatum Blvd Ste 106, Phoenix, AZ 85032': 'Paradise Valley'  
  }
  return siteMap[address]
}


/************ RUNID DISCOVERY ************/
function listRunIds_() {
  const sh = getOrCreateFactSheet_();
  const idx = headerIndexMap_(sh);
  const last = sh.getLastRow();
  if (last < 2) return [];
  const runCol = idx['RunId'];
  const rng = sh.getRange(2, runCol, last - 1, 1).getValues();
  const set = new Set(rng.map(r => r[0]).filter(Boolean));
  // Sort with most recent Period first if possible (RunId begins with period)
  return Array.from(set).sort().reverse();
}

function latestRunId_() {
  return listRunIds_()[0] || null;
}

/************ EXPORT ORCHESTRATION ************/
function Export_JE_By_Group_To_Sheets_Latest() {
  const runId = latestRunId_();
  if (!runId) throw new Error('No RunId found. Build the journal first.');
  exportGroupedToSheets_(runId);
}

function Export_JE_By_Group_To_CSV_Latest() {
  const runId = latestRunId_();
  if (!runId) throw new Error('No RunId found. Build the journal first.');
  exportGroupedToCsv_(runId);
}

function Export_JE_By_Group_To_Sheets_Choose() {
  const runId = promptRunId_();
  if (!runId) return;
  exportGroupedToSheets_(runId);
}

function Export_JE_By_Group_To_CSV_Choose() {
  const runId = promptRunId_();
  if (!runId) return;
  exportGroupedToCsv_(runId);
}

function promptRunId_() {
  const ids = listRunIds_();
  if (!ids.length) {
    SpreadsheetApp.getUi().alert('No RunIds found. Build the journal first.');
    return null;
  }
  const ui = SpreadsheetApp.getUi();
  const choice = ui.prompt(
    'Enter RunId to export',
    'Available (latest first):\n' + ids.slice(0, 10).join('\n') + (ids.length>10?'\n…':''),
    ui.ButtonSet.OK_CANCEL
  );
  if (choice.getSelectedButton() !== ui.Button.OK) return null;
  const runId = choice.getResponseText().trim();
  if (!ids.includes(runId)) throw new Error('RunId not found.');
  return runId;
}

/************ CORE GROUPED EXPORTS ************/
// Helper: aggregate a set of JE rows by selected columns, summing Debit/Credit
function normalizeDescription_(m) {
  // Trim, squash whitespace, cap length to keep sheets neat
  const s = String(m || '').trim().replace(/\s+/g, ' ');
  return s.length > 300 ? s.slice(0, 297) + '…' : s;
}

function aggregateRowsForJE_(rows, groupByCols, opts = {}) {
  const { journalNo = '' } = opts;

  const groups = {};
  const keyOf = (r) => groupByCols.map(c => {
    if (c === 'Description') return normalizeDescription_(r.Description);
    return String(r[c] ?? '');
  }).join('||');

  rows.forEach(r => {
    const key = keyOf(r);
    if (!groups[key]) {
      groups[key] = {
        JournalNo: journalNo,         
        Date:    formatDateForQBO_(r.Period),    // map to QBO "Date" and format for import
        Account:   r.Account,
        Debit:     0,
        Credit:    0,
        Description:      (groupByCols.includes('Description') ? normalizeDescription_(r.Description) : ''),
        // removed: Employee, Entity, Class
        Location:  r.Location,          // keep if you map in QBO
        Dept:      r.Dept || ''         // keep/remove as you prefer
      };
    }
    groups[key].Debit  += Number(r.Debit  || 0);
    groups[key].Credit += Number(r.Credit || 0);
  });

  return Object.values(groups).map(r => ({
    ...r,
    Debit:  r.Debit  ? Number(r.Debit)  : '',
    Credit: r.Credit ? Number(r.Credit) : ''
  }));
}

function getExportAggregationRules_() {
  const rules = loadKeyValue_(SpreadsheetApp.getActive(), 'Config_Rules') || {};
  const agg = String(rules['Export_Aggregate'] || 'FALSE').toUpperCase() === 'TRUE';
  const raw = (rules['Export_GroupBy'] || '').trim();
  const groupBy = raw ? raw.split(',').map(s => s.trim()).filter(Boolean)
                      : ['Account','Location']; // default
  return { aggregate: agg, groupBy };
}

function getJournalSheetName_(groupKey, period, cfg){
  var { entity, location } = parseGroupKey_(groupKey);
  const abbrPeriod = period.substring(2);
  const isPaying = String(entity) === String(cfg.rules.PayingEntity);
  let jName = `JE_${abbrPeriod}_${entity}` //always
  if(isPaying){ //include location on paying entity only
    cfg.locations.forEach(l => { // use abbr if avail
      if(l.code === location) location = l.abbr
    })
    jName += `_${location}`
  } 
  jName = safeName_(jName)
  return jName;
}

function getJournalQboName_(groupKey, period, cfg){
  var { entity, location } = parseGroupKey_(groupKey);
  const abbrPeriod = period.substring(2);
  const isPaying = String(entity) === String(cfg.rules.PayingEntity);
  let jName = `PR_${abbrPeriod}_${entity}` //always
  if(isPaying){ //include location on paying entity only
    cfg.locations.forEach(l => { // use abbr if avail
      if(l.code === location) location = l.abbr
    })
    jName += `_${location}`
  } 
  jName = safeName_(jName)
  return jName;
}

function exportGroupedToSheets_(runId) {
  const { rows, headers, period } = fetchRowsForRun_(runId);
  const groups = groupByEntityLocation_(rows, headers);
  const ss = SpreadsheetApp.getActive();

  // Clean preexisting JE_ sheets for this period (optional)
  deleteOldOutputSheetsForPeriod_(period);
  const cfg = loadAllConfigs_();

  const { aggregate, groupBy } = getExportAggregationRules_();

  Object.keys(groups).forEach(key => {
    toast('Exporting sheet for ' + key);

    const sheetName = getJournalSheetName_(key, period, cfg)
    let out = ss.getSheetByName(sheetName);
    if (out) ss.deleteSheet(out);

    // insert sheet and move to end
    out = ss.insertSheet(sheetName);
    const totalSheets = ss.getNumSheets();
    ss.moveActiveSheet(totalSheets);

    const cols = exportColumns_();
    out.getRange(1,1,1,cols.length).setValues([cols]);

    let outRows = groups[key];
    if (aggregate) {
      // entity is already split per sheet; aggregate by Account + Location (or your override)
      outRows = aggregateRowsForJE_(outRows, groupBy, { journalNo: sheetName });
    }

    outRows.sort((a, b) => {
      const aIsDebit = Number(a.Debit || 0) > 0;
      const bIsDebit = Number(b.Debit || 0) > 0;

      // 1️⃣ Debits first
      if (aIsDebit !== bIsDebit) return aIsDebit ? -1 : 1;

      // 2️⃣ Within each, alphabetic by Account
      return (a.Account || '').localeCompare(b.Account || '');
    });

    const data = outRows.map(r => cols.map(c => r[c] ?? ''));
    if (data.length) {
      // Write the JE rows first
      out.getRange(2, 1, data.length, cols.length).setValues(data);

      // Compute totals for Debit and Credit columns
      const debitColIndex = cols.indexOf('Debit');
      const creditColIndex = cols.indexOf('Credit');
      const descriptionColIndex  = cols.indexOf('Description');

      const totalRow = new Array(cols.length).fill('');

      if (debitColIndex >= 0) {
        const totalDebit = outRows.reduce((sum, r) => sum + (parseFloat(r['Debit']) || 0), 0);
        totalRow[debitColIndex] = totalDebit;
      }

      if (creditColIndex >= 0) {
        const totalCredit = outRows.reduce((sum, r) => sum + (parseFloat(r['Credit']) || 0), 0);
        totalRow[creditColIndex] = totalCredit;
      }

      if (descriptionColIndex >= 0) totalRow[descriptionColIndex] = 'TOTALS';

      // Write totals row below the data
      const totalRowNum = data.length + 2;
      out.getRange(totalRowNum, 1, 1, cols.length).setValues([totalRow]);

      // Style totals row
      const totalRange = out.getRange(totalRowNum, 1, 1, cols.length);
      totalRange
        .setFontWeight('bold')
        .setBackground('#f3f3f3')
        .setBorder(true, true, true, true, false, false);

      // Optional: format as currency if columns are numeric
      if (debitColIndex >= 0)
        out.getRange(2, debitColIndex + 1, data.length + 1).setNumberFormat('#,##0.00');
      if (creditColIndex >= 0)
        out.getRange(2, creditColIndex + 1, data.length + 1).setNumberFormat('#,##0.00');
    }

    out.setFrozenRows(1);
    autosizeCols_(out, cols.length);
  });

  SpreadsheetApp.getUi().alert(`Exported ${Object.keys(groups).length} sheet(s) for ${period}.`);
}

function exportGroupedToCsv_(runId) {
  const { rows, headers, period } = fetchRowsForRun_(runId);
  const groups = groupByEntityLocation_(rows, headers);

  const { aggregate, groupBy } = getExportAggregationRules_(); // reuse helper
  const root = ensureFolder_(EXPORT_BASE_FOLDER);
  const periodFolder = ensureFolderIn_(root, period);

  const cfg = loadAllConfigs_();
  const initials = getUserInitials_();

  Object.keys(groups).forEach(key => {
    const { entity, location } = parseGroupKey_(key);
    const cols = exportColumns_();
    const journalName = getJournalQboName_(key, period, cfg)
    
    let outRows = groups[key];
    if (aggregate) {
      // entity already split by file; aggregate by Account+Location (or override via Config_Rules)
      outRows = aggregateRowsForJE_(outRows, groupBy, { journalNo: journalName });
    }

    // add memo 
    if (outRows.length) {
      outRows[0].Memo = `Payroll JE Builder (${initials})`;
      for (let i = 1; i < outRows.length; i++) outRows[i].Memo = '';
    }

    // Optional: stable sort to put debits (expenses) before credits
    // outRows.sort((a,b) =>
    //   (Number(b.Debit||0) - Number(a.Debit||0)) ||
    //   String(a.Account||'').localeCompare(String(b.Account||''))
    // );

    outRows.sort((a, b) => {
      const aIsDebit = Number(a.Debit || 0) > 0;
      const bIsDebit = Number(b.Debit || 0) > 0;

      // 1️⃣ Debits first
      if (aIsDebit !== bIsDebit) return aIsDebit ? -1 : 1;

      // 2️⃣ Within each, alphabetic by Account
      return (a.Account || '').localeCompare(b.Account || '');
    });

    const csvRows = [cols].concat(
      outRows.map(r => cols.map(c => valueToCsv_(r[c])))
    );
    const csv = csvRows.map(r => r.join(',')).join('\n');

    
    const blob = Utilities.newBlob(csv, 'text/csv', journalName + '.csv');
    periodFolder.createFile(blob);
  });

  SpreadsheetApp.getUi().alert(
    `Exported ${Object.keys(groups).length} CSV file(s) to Drive → ${EXPORT_BASE_FOLDER}/${period}`
  );
}

/************ FETCH & GROUP ************/
function fetchRowsForRun_(runId) {
  const sh = getOrCreateFactSheet_();
  const idx = headerIndexMap_(sh);
  const last = sh.getLastRow();
  const headers = sh.getRange(1,1,1,sh.getLastColumn()).getValues()[0];
  const all = last < 2 ? [] : sh.getRange(2,1,last-1,sh.getLastColumn()).getValues();

  const runCol = idx['RunId']-1;
  const periodCol = idx['Period']-1;

  const rows = all.filter(r => r[runCol] === runId).map(r => {
    const obj = {};
    headers.forEach((h,i)=>obj[h]=r[i]);
    return obj;
  });
  if (!rows.length) throw new Error('Selected RunId has no rows.');

  const rawPeriod = rows[0]['Period'];
  let period = '';

  if (rawPeriod instanceof Date) {
    period = Utilities.formatDate(rawPeriod, Session.getScriptTimeZone(), 'yyyy-MM-dd');
  } else if (typeof rawPeriod === 'string' && rawPeriod.trim()) {
    const dt = new Date(rawPeriod);
    if (!isNaN(dt.getTime())) {
      period = Utilities.formatDate(dt, Session.getScriptTimeZone(), 'yyyy-MM-dd');
    } else {
      period = rawPeriod.trim(); // fallback
    }
  }
  return { rows, headers, period };
}

function groupByEntityLocation_(rows) {
  const groups = {};

  // Group rows by Entity::Location
  rows.forEach(r => {
    const ent = cleanKey_(r['Entity'] || '(blank)');
    const loc = cleanKey_(r['Location'] || '(blank)');
    const key = `${ent}::${loc}`;
    (groups[key] = groups[key] || []).push(r);
  });

  // Sort keys by Entity then Location
  const sortedKeys = Object.keys(groups).sort((a, b) => {
    const [entA, locA] = a.split('::');
    const [entB, locB] = b.split('::');
    const entCmp = entA.localeCompare(entB, undefined, { sensitivity: 'base' });
    return entCmp !== 0 ? entCmp : locA.localeCompare(locB, undefined, { sensitivity: 'base' });
  });

  // Return a new object with sorted order
  const sortedGroups = {};
  sortedKeys.forEach(k => sortedGroups[k] = groups[k]);
  return sortedGroups;
}

function cleanKey_(s) {
  return String(s || '').trim().replace(/\s+/g, ' ');
}

function parseGroupKey_(key) {
  const [entity, location] = key.split('::');
  return { entity, location };
}

/************ PURGE ************/
function deleteOldOutputSheetsForPeriod_(period) {
  toast('Deleting old export sheets for same period...');
  const ss = SpreadsheetApp.getActive();
  const re = new RegExp(`^JE_.*_${period}$`);
  ss.getSheets().forEach(sh => {
    if (re.test(sh.getName())) ss.deleteSheet(sh);
  });
}

function Purge_All_JournalLines_() {
  toast('Purging Journal_Lines...');
  const sh = getOrCreateFactSheet_();
  sh.clear();
  sh.getRange(1,1,1,FACT_HEADERS.length).setValues([FACT_HEADERS]);
  sh.setFrozenRows(1);
}

function Purge_RunId_() {
  const ui = SpreadsheetApp.getUi();
  const runId = promptRunId_();
  if (!runId) return;
  const sh = getOrCreateFactSheet_();
  removeByRunId_(sh, runId);
  ui.alert(`Removed rows for RunId: ${runId}`);
}

function Purge_All_JE_Export_Sheets_() {
  const ss = SpreadsheetApp.getActive();
  const all = ss.getSheets();
  const jeSheets = all.filter(s => /^JE_/.test(s.getName()));

  if (!jeSheets.length) {
    toast('No JE export sheets found.');
    SpreadsheetApp.getUi().alert('No JE export sheets were found (names starting with "JE_").');
    return;
  }

  // Show a confirmation with first few names
  const preview = jeSheets.slice(0, 10).map(s => '• ' + s.getName()).join('\n');
  const moreMsg = jeSheets.length > 10 ? `\n… and ${jeSheets.length - 10} more` : '';
  const msg =
    `This will permanently delete ${jeSheets.length} JE export sheet(s):\n\n${preview}${moreMsg}\n\nProceed?`;

  const ui = SpreadsheetApp.getUi();
  const resp = ui.alert('Confirm purge of JE export sheets', msg, ui.ButtonSet.YES_NO);
  if (resp !== ui.Button.YES) { toast('Purge cancelled.'); return; }

  toast('Purging JE export sheets…');
  jeSheets.forEach(s => ss.deleteSheet(s));
  toast(`Purged ${jeSheets.length} JE export sheet(s).`);
  ui.alert(`Done. Purged ${jeSheets.length} JE export sheet(s).`);
}

function List_JE_Export_Sheets_() {
  const ss = SpreadsheetApp.getActive();
  const names = ss.getSheets().map(s => s.getName()).filter(n => /^JE_/.test(n));
  SpreadsheetApp.getUi().alert(
    names.length
      ? `Found ${names.length} JE export sheet(s):\n\n${names.slice(0,30).join('\n')}${names.length>30?'\n…':''}`
      : 'No JE export sheets found.'
  );
}

function removeByRunId_(sh, runId) {
  const idx = headerIndexMap_(sh);
  if (!idx['RunId']) return;
  const last = sh.getLastRow();
  if (last < 2) return;
  const col = idx['RunId'];
  const vals = sh.getRange(2,col,last-1,1).getValues().map(r=>r[0]);
  const dels = [];
  vals.forEach((v,i)=>{ if (v===runId) dels.push(i+2); });
  for (let i=dels.length-1; i>=0; i--) sh.deleteRow(dels[i]);
}


/************ UTIL ************/

function logd(msg, obj) {
  if (!DEBUG) return;
  const s = (obj === undefined) ? msg : `${msg}: ${typeof obj==='string'?obj:JSON.stringify(obj)}`;
  console.log(s); Logger.log(s);
}
function toast(msg) {
  try { SpreadsheetApp.getActive().toast(String(msg)); } catch(e) {}
}

/** Return names of tabs you want to allow (filters out config/output/etc.) */
function listCandidateSheetNames_() {
  const ss = SpreadsheetApp.getActive();
  const EXCLUDE_EXACT = new Set([
    'Journal_Lines','Processed Data','Dropdown Data',
    'Pattern_Check','Pattern_Profile','Parser_Snapshot','Pivot Table','Instructions'
  ]);
  const EXCLUDE_PREFIX = ['Config_', 'JE_']; // config tabs, exported JE tabs
  const EXCLUDE_REGEXES = [
    /^Config\b/i,
    /^JE_/i
  ];

  return ss.getSheets()
    .filter(sh => !sh.isSheetHidden())
    .map(sh => sh.getName())
    .filter(name => !EXCLUDE_EXACT.has(name))
    .filter(name => !EXCLUDE_PREFIX.some(p => name.startsWith(p)))
    .filter(name => !EXCLUDE_REGEXES.some(re => re.test(name)))
    .sort((a,b)=>a.localeCompare(b));
}

function exportColumns_() {
  // Optional: allow override via Config_Rules (comma-separated list)
  const ss = SpreadsheetApp.getActive();
  const rules = loadKeyValue_(ss, 'Config_Rules');
  const raw = (rules['Export_Columns'] || '').trim();
  if (raw) {
    return raw.split(',').map(s => s.trim()).filter(Boolean);
  }
  return EXPORT_COLUMNS_DEFAULT.slice();
}

function ensureFolder_(name) {
  const it = DriveApp.getFoldersByName(name);
  return it.hasNext() ? it.next() : DriveApp.createFolder(name);
}

function ensureFolderIn_(parent, name) {
  const it = parent.getFoldersByName(name);
  return it.hasNext() ? it.next() : parent.createFolder(name);
}

function valueToCsv_(v) {
  if (v == null) return '';
  const s = String(v);
  // Quote if contains comma/quote/newline
  if (/[",\n]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
  return s;
}

function safeName_(s) {
  return String(s).slice(0,99).replace(/[\\/:*?\[\]]/g,' ');
}

function cleanKey_(s) {
  return String(s).replace(/,/g,' ').replace(/\s+/g,' ').trim();
}

function autosizeCols_(sh, n) {
  for (let c=1; c<=n; c++) sh.autoResizeColumn(c);
}

/** Try to get initials automatically; else prompt once and store. */
// function getUserInitials_() {
//   const props = PropertiesService.getUserProperties();
//   let initials = (props.getProperty('JE_INITIALS') || '').trim();
//   if (initials) return initials;

//   // Try from active/effective user email
//   let email = tryGetEmail_();
//   if (email) {
//     initials = deriveInitialsFromEmail_(email);
//   }

//   // If still empty, prompt
//   if (!initials) {
//     const ui = SpreadsheetApp.getUi();
//     const resp = ui.prompt('Set your initials', 'Enter 2–4 letters for tagging JE exports:', ui.ButtonSet.OK_CANCEL);
//     if (resp.getSelectedButton() === ui.Button.OK) {
//       initials = String(resp.getResponseText() || '').trim().toUpperCase();
//     }
//   }

//   if (initials) props.setProperty('JE_INITIALS', initials);
//   return initials || 'NA';
// }

function getUserInitials_() {
  const email = tryGetEmail_();   // your existing helper
  return deriveInitialsFromEmailStub_(email);
}

function deriveInitialsFromEmailStub_(email) {
  if (!email) return 'USER';

  // everything before "@"
  const stub = email.split('@')[0] || '';

  // keep alphas only + uppercase + max 4 chars
  const cleaned = stub.replace(/[^A-Za-z]/g, '').toUpperCase().slice(0,4);

  return cleaned || 'USER';
}

/** Best-effort email lookup (may be blank for consumer accounts). */
function tryGetEmail_() {
  try {
    const a = Session.getActiveUser().getEmail();   // often blank for personal domains
    if (a) return a;
  } catch (_) {}
  try {
    const e = Session.getEffectiveUser().getEmail();
    if (e) return e;
  } catch (_) {}
  try {
    const owner = DriveApp.getFileById(SpreadsheetApp.getActive().getId()).getOwner().getEmail();
    if (owner) return owner;
  } catch (_) {}
  return '';
}

/** Heuristic: make initials from “first.last@” or similar local parts. */
function deriveInitialsFromEmail_(email) {
  const local = String(email || '').split('@')[0];
  if (!local) return '';
  const tokens = local.split(/[._\-+]+/).filter(Boolean);
  if (tokens.length >= 2) {
    return (tokens[0][0] + tokens[1][0]).toUpperCase();
  }
  // Single token: take first two letters
  return local.slice(0, 2).toUpperCase();
}

/** Append our tag to Description text. */
function withJeTagInDescription_(desc, initials) {
  const tag = `Payroll JE Builder - ${initials}`;
  desc = String(desc || '').trim();
  return desc ? `${desc} | ${tag}` : tag;
}
