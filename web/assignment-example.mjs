// The static site has no accounts. Use the same queue and analysis views with
// a fixed exercise. Only this tab's synthetic votes survive page navigation.
const storage = 'agent-eval.assignment-example.v1';
const version = 'exercise';
const reviewers = ['Alex','Sam','Lee'];
const cards = [
  ['B001','Calculation','What is 15% of 200?',30,30],
  ['B002','Lookup','Return the currency code for euros.','EUR','USD'],
  ['B003','Calculation','How many units remain after shipping 7 of 19?',12,12]
].map(([key,category,input,reference,answer]) => ({
  key,category,input:JSON.stringify(input),reference:JSON.stringify(reference),answer:JSON.stringify(answer)
}));

function exercise() {
  const saved = JSON.parse(sessionStorage.getItem(storage) || 'null');
  const votes = saved ?? [['yes','no','yes'],['yes','yes',null],[null,null,null]];
  const disputes = cards.map((_,i) => ['yes','no'].every(v => [votes[0][i],votes[1][i]].includes(v)));
  return {votes,disputes};
}

export function previewQueue(path,{body} = {}) {
  const {votes,disputes} = exercise();
  const guidance = 'Check the value and its type against the reference.';
  const progress = reviewers.map((reviewer,i) => ({reviewer,role:i === 2 ? 'arbiter' : 'reviewer',
    done:votes[i].filter(Boolean).length,total:i === 2 ? disputes.filter(Boolean).length : cards.length}));
  if (path === 'assignments') return {team:false,assignments:[{
    id:version,run_id:'demo-1',total:cards.length,guidance,progress,disputes:progress[2].total,
    resolved:votes[2].filter(v => v === 'yes' || v === 'no').length
  }]};
  const [route,query] = path.split('?');
  const slot = reviewers.indexOf(body?.reviewer ?? new URLSearchParams(query).get('reviewer'));
  if (slot < 0 || !route.startsWith('assignments/'+version+'/')) throw Error('Open the example assignment.');
  const available = i => slot !== 2 || disputes[i];
  if (body) {
    const index = cards.findIndex(c => route.endsWith('/votes/'+c.key));
    if (index < 0 || !available(index) || votes[slot][index]) throw Error('This vote is unavailable.');
    votes[slot][index] = body.vote;
    sessionStorage.setItem(storage,JSON.stringify(votes));
    return;
  }
  return {...progress[slot],guidance,cards:cards.map((c,i) => ({...c,vote:votes[slot][i]}))
    .filter((_,i) => available(i))};
}

export function resetExercise() {
  sessionStorage.removeItem(storage);
}

export function exampleResults() {
  const {votes} = exercise();
  function key(n,decisions) {
    const run = 'demo-'+n;
    return {schema:'agent-eval-validation/1',version,excluded:0,source:'Synthetic assignment',
      assignment:'example-1',judgeInfo:{run,model:'demo',evaluatorId:run,
        evaluatorName:'Answer quality',evaluatorVersion:n},
      items:cards.map(({key,category},i) => ({key,case:'exercise-'+key,group:'g'+i,
        track:'answers',sample:'run',category,checks:[{metric:'answer',field:'answer',decision:decisions[i]}]}))};
  }
  const ballots = votes.map((row,i) => !row.some(Boolean) ? null : {version,reviewer:String(i),
    answers:Object.fromEntries(cards.map(({key},j) => [key,{answer:row[j] ?? ''}]))});
  return {first:key(1,[true,true,false]),next:key(2,[true,false,true]),ballots};
}
