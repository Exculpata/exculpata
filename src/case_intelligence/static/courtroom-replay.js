// Replay the typed leaves independently of both the Merkle hash and the viewer.
const CourtroomReplay = (() => {
  "use strict";
  const {add, calculation} = BinderIntegrity;
  const check = ok => { if (!ok) throw Error("Invalid evidence record or calculation"); };
  const text = value => typeof value === "string";
  const integer = Number.isSafeInteger;
  const id = value => text(value) && /^[a-zA-Z0-9_.-]{1,200}$/.test(value);
  const hash = value => text(value) && /^[a-f0-9]{64}$/.test(value);
  function fields(row, expected) {
    const keys = expected.split(" ");
    check(row && typeof row === "object" && !Array.isArray(row) &&
      Object.keys(row).length === keys.length && keys.every(k => Object.hasOwn(row,k)));
  }
  function array(value, max) {
    check(Array.isArray(value) && value.length && value.length <= max);
    return value;
  }
  const abs = n => n < 0n ? -n : n;
  function rational(n, d = 1n) {
    check(d !== 0n);
    let a = abs(n), b = abs(d);
    while (b) [a,b] = [b,a % b];
    const gcd = d < 0n ? -a : a;
    return [n / gcd, d / gcd];
  }
  function number(raw) {
    check(text(raw) && raw.length <= 256 && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(raw));
    return rational(BigInt(raw.replace(".","")), 10n ** BigInt((raw.split(".")[1] || "").length));
  }
  const sum = ([a,b], [c,d]) => rational(add(a*d,b*c),b*d);
  const product = ([a,b], [c,d]) => rational(a*c,b*d);
  const quotient = ([a,b], [c,d]) => rational(a*d,b*c);
  const neg = ([a,b]) => [-a,b];
  const compare = ([a,b], [c,d]) => a*d - c*b;
  const zero = rational(0n);
  const min = (a,b) => compare(a,b) <= 0n ? a : b;
  const value = ([n,d]) => d === 1n ? String(n) : "{n}/{d}".replace("{n}",n).replace("{d}",d);
  const floor = ([n,d]) => n/d - (n < 0n && n%d ? 1n : 0n);
  function position(step, seen) {
    const pair = [step.page,step.row];
    const key = JSON.stringify(pair);
    check(pair.every(n => integer(n) && n > 0 && n < 2**31) && !seen.has(key));
    seen.add(key);
  }
  function trace(row) {
    fields(row,"id kind source currency model steps remaining spent_traced");
    check(["LIBR","FIFO","LIFO"].includes(row.model) && text(row.currency) && /^[A-Z]{3}$/.test(row.currency));
    const seen = new Set(), lots = [];
    let balance = zero, marked = zero, deposits = zero, head = 0;
    for (const step of array(row.steps,100000)) {
      fields(step,"amount traced balance remaining page row");
      position(step,seen);
      let amount = number(step.amount);
      check(typeof step.traced === "boolean" && (!step.traced || amount[0] > 0n));
      balance = sum(balance,amount);
      check(balance[0] >= 0n && compare(balance,number(step.balance)) === 0n);
      if (step.traced) {
        deposits = sum(deposits,amount);
        marked = sum(marked,amount);
      }
      if (row.model === "LIBR") marked = min(marked,balance);
      else if (amount[0] > 0n) lots.push({amount, marked:step.traced});
      else while (amount[0] < 0n) {
        const lot = row.model === "FIFO" ? lots[head] : lots.at(-1);
        const used = min(neg(amount),lot.amount);
        amount = sum(amount,used);
        lot.amount = sum(lot.amount,neg(used));
        if (lot.marked) marked = sum(marked,neg(used));
        if (!lot.amount[0]) {
          if (row.model === "FIFO") head++;
          else lots.pop();
        }
      }
      check(compare(marked,number(step.remaining)) === 0n);
    }
    check(compare(marked,number(row.remaining)) === 0n &&
      compare(sum(deposits,neg(marked)),number(row.spent_traced)) === 0n);
  }
  function interest(row) {
    fields(row,"id kind source steps exact_lower_percent exact_upper_percent");
    const seen = new Set();
    let low = rational(100n), high = low;
    for (const step of array(row.steps,64)) {
      fields(step,"page row shares outstanding split issued options convertible unknown_pool");
      position(step,seen);
      const quantities = [step.shares === "REDACTED" ? "0" : step.shares, step.outstanding,step.split,
        step.issued,step.options,step.convertible,step.unknown_pool].map(number);
      check(quantities.every(q => q[0] >= 0n));
      const [owned,total,split,issued,options,convertible,pool] = quantities;
      const base = sum(product(total,split),issued), held = product(owned,split), rights = sum(options,convertible);
      check(split[0] > 0n && total[0] > 0n && compare(owned,total) <= 0n && compare(sum(held,pool),base) <= 0n);
      low = product(low,quotient(held,base));
      high = product(high,quotient(sum(sum(held,pool),rights),sum(base,rights)));
    }
    check(value(low) === row.exact_lower_percent && value(high) === row.exact_upper_percent);
  }
  function extremum(planes, bound, direction) {
    let lower, upper, blocked = false;
    const order = ([a,b],[c,d]) => compare(a,c) || compare(b,d);
    for (const [a,b,c] of planes) {
      const residual = sum(rational(c), product(rational(-a), bound));
      if (!b) {
        check(residual[0] >= 0n);
        if (!residual[0] && direction * a > 0n) blocked = true;
      } else {
        const item = [quotient(residual,rational(b)), rational(-direction*a,b)];
        if (b > 0n && (!upper || order(item,upper) < 0n)) upper = item;
        if (b < 0n && (!lower || order(item,lower) > 0n)) lower = item;
      }
    }
    check(lower && upper && compare(lower[0],upper[0]) <= 0n && (blocked || order(lower,upper) > 0n));
  }
  function calibration(row) {
    const affine = row.kind === "affine";
    fields(row,affine ? "id kind source stream anchors offsets exact_ppm exact_offset_ms max_ppm" :
      "id kind source stream anchors offsets");
    check(text(row.stream) && /^[\p{L}\p{N}_ .:+-]{1,100}$/u.test(row.stream));
    check(array(row.offsets,2).length === 2 && row.offsets.every(integer));
    let low, high, planes = [];
    const million = 1000000n;
    if (affine) {
      check(integer(row.max_ppm) && row.max_ppm >= 0 && row.max_ppm < 1000000);
      planes = [[1n,0n,BigInt(row.max_ppm)],[-1n,0n,BigInt(row.max_ppm)]];
    }
    for (const anchor of array(row.anchors,10000)) {
      fields(anchor,"local_ms master_ms uncertainty_ms support");
      check(text(anchor.support) && /^Row [0-9]+$/.test(anchor.support));
      check([anchor.local_ms,anchor.master_ms,anchor.uncertainty_ms].every(integer) && anchor.uncertainty_ms >= 0);
      const local = BigInt(anchor.local_ms), delta = BigInt(anchor.master_ms)-local;
      const radius = BigInt(anchor.uncertainty_ms);
      if (low === undefined || low < delta-radius) low = delta-radius;
      if (high === undefined || high > add(delta,radius)) high = add(delta,radius);
      if (affine) for (const sign of [-1n,1n]) {
        planes.push([sign*local,sign*million,add(sign*delta,radius)*million]);
      }
    }
    if (affine) {
      for (const bounds of [row.exact_ppm, row.exact_offset_ms]) {
        check(array(bounds,2).length === 2);
        const values = bounds.map((raw,i) => {
          check(text(raw) && raw.length <= 100 && /^-?[0-9]+(?:\/[1-9][0-9]*)?$/.test(raw));
          const parsed = rational(...raw.split("/").map(n => BigInt(n)));
          check(value(parsed) === raw);
          extremum(planes,parsed,i ? 1n : -1n);
          return parsed;
        });
        low = floor(values[0]);
        high = -floor(neg(values[1]));
        planes = planes.map(([a,b,c]) => [b,a,c]);
      }
    }
    check(low <= high && low === BigInt(row.offsets[0]) && high === BigInt(row.offsets[1]));
  }
  function infeasible(edges) {
    const distance = new Map();
    for (const edge of edges) {
      distance.set(edge.left,0n);
      distance.set(edge.right,0n);
    }
    for (let i = 0; i < distance.size; i++) {
      let changed = false;
      for (const edge of edges) {
        const candidate = add(distance.get(edge.right),BigInt(edge.upper));
        if (candidate < distance.get(edge.left)) {
          changed = true;
          distance.set(edge.left,candidate);
        }
      }
      if (!changed) return false;
    }
    return Boolean(distance.size);
  }
  function gap(row,original) {
    fields(row,"id kind before after first last");
    for (const edge of [row.before,row.after]) {
      fields(edge,"source label basis load_sha256");
      check(original(edge.source) && ((edge.basis === "filename candidate" && edge.load_sha256 === "") ||
        (edge.basis === "load file" && hash(edge.load_sha256))));
    }
    const labels = [row.before.label,row.first,row.last,row.after.label].map(x => {
      check(text(x) && !/[\p{C}\p{Z}]/u.test(x));
      const parts = /^([^\p{Nd}\s/\\]{0,48})([0-9]{1,18})$/u.exec(x);
      check(parts);
      return parts;
    });
    check(labels.every(m => m[1] === labels[0][1] && m[2].length === labels[0][2].length));
    const [a,b,c,d] = labels.map(m => BigInt(m[2]));
    check(a === b - 1n && b <= c && c === d - 1n);
  }
  function arithmetic(row,byId,isSource) {
    fields(row,"id kind operation inputs precision result");
    const deps = new Set();
    const clock = ["seconds_between","minutes_between","days_between"].includes(row.operation);
    check(row.operation !== "reference_audit");
    for (const input of array(row.inputs,5000)) {
      fields(input,Object.hasOwn(input,"refs") ? "id value refs" : "id value");
      const source = byId.get(input.id), extra = Object.hasOwn(input,"refs") ? input.refs : [];
      check(source && Array.isArray(extra) && extra.length <= 5000);
      if (source.kind === "calculation") {
        check(!extra.length && source.result === input.value);
        deps.add(input.id);
      } else check(isSource(input.id) && extra.every(isSource));
      if (clock) {
        check(text(input.value) && input.value.length <= 64 && input.value.trim() === input.value);
        if (row.operation !== "days_between") check(
          /^\d{1,3}:[0-5]\d(?::[0-5]\d)?(?:\.\d{1,6})?$/.test(input.value) ||
          /^\d{4}-\d\d-\d\d[Tt ]\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(?:[Zz]|[+-]\d\d:?\d\d)?$/.test(input.value));
      } else number(input.value);
    }
    number(row.result);
    check(calculation(row));
    return deps;
  }
  function validate(records, manifest) {
    array(records,100000);
    const byId = new Map(records.map(r => [r.id,r]));
    check(byId.size === records.length);
    const original = key => byId.get(key)?.kind === "original";
    const source = key => original(key) || byId.get(key)?.kind === "locator";
    const paths = new Set(), calculations = new Map();
    const files = new Map((manifest?.files || []).map(f => [f.path,f]));
    for (const row of records) {
      check(id(row.id));
      switch (row.kind) {
        case "private":
          fields(row,"id kind sha256");
          check(hash(row.sha256));
          break;
        case "original": {
          fields(row,"id kind version path media_type sha256");
          check(id(row.version) && hash(row.sha256) && text(row.media_type));
          check(text(row.path) && row.path.startsWith("originals/") && !/[\\:\p{Cc}\p{Cf}]/u.test(row.path)
            && row.path.split("/").every(k => k && k !== "." && k !== ".."));
          const key = row.path.toLowerCase();
          check(!paths.has(key));
          paths.add(key);
          if (manifest) {
            const file = files.get(row.path);
            check(file && file.document_id === row.id && file.source_version_id === row.version &&
              file.sha256 === row.sha256 && file.media_type === row.media_type);
          }
          break;
        }
        case "calculation": calculations.set(row.id, arithmetic(row,byId,source)); break;
        case "label_gap": gap(row,original); break;
        case "unsat": {
          fields(row,"id kind constraints");
          const edges = array(row.constraints,128);
          for (const edge of edges) {
            fields(edge,"left right upper refs");
            check(id(edge.left) && id(edge.right) && integer(edge.upper) &&
              Array.isArray(edge.refs) && edge.refs.length && edge.refs.every(source));
          }
          check(infeasible(edges) && edges.every((_,i) => !infeasible(edges.filter((e,j) => j !== i))));
          break;
        }
        default:
          check(original(row.source));
          switch (row.kind) {
            case "locator":
              fields(row,"id kind source unit digest token");
              check(text(row.unit) && row.unit && hash(row.digest) && text(row.token) && /^[0-9a-f]{40}$/.test(row.token));
              break;
            case "frame":
              fields(row,"id kind source sha256 page bbox");
              check(hash(row.sha256) && integer(row.page) && row.page > 0);
              if (row.bbox !== null) {
                check(array(row.bbox,4).length === 4);
                const [x,y,right,bottom] = row.bbox.map(number), one = rational(1n);
                check(x[0] >= 0n && y[0] >= 0n && compare(x,right) < 0n && compare(y,bottom) < 0n &&
                  compare(right,one) <= 0n && compare(bottom,one) <= 0n &&
                  Number(row.bbox[0]) < Number(row.bbox[2]) && Number(row.bbox[1]) < Number(row.bbox[3]));
              }
              break;
            case "clip":
              fields(row,"id kind source sha256 start_ms end_ms media_type subtitle");
              check(hash(row.sha256) && ["video/mp4","audio/wav"].includes(row.media_type) &&
                integer(row.start_ms) && integer(row.end_ms) && row.start_ms >= 0 && row.start_ms < row.end_ms &&
                text(row.subtitle));
              break;
            case "affine": case "calibration": calibration(row); break;
            case "trace": trace(row); break;
            case "interest": interest(row); break;
            default: throw Error("Unsupported record");
          }
      }
    }
    const ready = [], users = new Map();
    for (const [key,deps] of calculations) {
      if (!deps.size) ready.push(key);
      for (const prior of deps) {
        if (!users.has(prior)) users.set(prior,[]);
        users.get(prior).push(key);
      }
    }
    while (ready.length) {
      const key = ready.pop();
      for (const dependent of users.get(key) || []) {
        const inputs = calculations.get(dependent);
        inputs.delete(key);
        if (!inputs.size) ready.push(dependent);
      }
      calculations.delete(key);
    }
    check(calculations.size === 0);
  }
  return {validate};
})();
