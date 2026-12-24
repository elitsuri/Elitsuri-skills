// Orbital Forge - pure game logic (browser + Node tests). Original game.
(function (root) {
  'use strict';
  var SIZE = 4;
  var MAX_TIER = 10;
  var NAMES = ['','Dust','Pebble','Asteroid','Moonlet','Moon','Planet','Gas Giant','Star','Neutron Star','Singularity'];
  var ICONS = ['','·','●','◆','◐','🌙','🪐','🟠','⭐','💠','🕳️'];

  function emptyBoard(){ return Array(SIZE*SIZE).fill(0); }
  function emptyCells(board){ var r=[]; for(var i=0;i<board.length;i++) if(!board[i]) r.push(i); return r; }
  function spawn(board, rng, tier){
    rng = rng || Math.random;
    var cells = emptyCells(board);
    if(!cells.length) return -1;
    var idx = cells[Math.floor(rng()*cells.length)];
    board[idx] = tier || (rng() < 0.85 ? 1 : 2);
    return idx;
  }
  function slideLine(line){
    var vals = line.filter(function(v){return v!==0;});
    var out=[], gained=0, merges=0;
    for(var i=0;i<vals.length;i++){
      if(i+1<vals.length && vals[i]===vals[i+1] && vals[i]<MAX_TIER){
        var t=vals[i]+1; out.push(t); gained += Math.pow(2,t)*10; merges++; i++;
      } else out.push(vals[i]);
    }
    while(out.length<SIZE) out.push(0);
    return {line:out, gained:gained, merges:merges};
  }
  function move(board, dir){
    var next = emptyBoard(), totalGain=0, totalMerges=0, moved=false;
    for(var i=0;i<SIZE;i++){
      var line=[];
      for(var j=0;j<SIZE;j++){
        var r,c;
        if(dir==='left'){r=i;c=j;} else if(dir==='right'){r=i;c=SIZE-1-j;}
        else if(dir==='up'){r=j;c=i;} else if(dir==='down'){r=SIZE-1-j;c=i;}
        else throw new Error('bad dir '+dir);
        line.push(board[r*SIZE+c]);
      }
      var res=slideLine(line); totalGain+=res.gained; totalMerges+=res.merges;
      for(var k=0;k<SIZE;k++){
        var r2,c2;
        if(dir==='left'){r2=i;c2=k;} else if(dir==='right'){r2=i;c2=SIZE-1-k;}
        else if(dir==='up'){r2=k;c2=i;} else {r2=SIZE-1-k;c2=i;}
        next[r2*SIZE+c2]=res.line[k];
        if(next[r2*SIZE+c2]!==board[r2*SIZE+c2]) moved=true;
      }
    }
    return {board:next, gained:totalGain, merges:totalMerges, moved:moved};
  }
  function canMove(board){
    if(emptyCells(board).length) return true;
    for(var r=0;r<SIZE;r++) for(var c=0;c<SIZE;c++){
      var v=board[r*SIZE+c];
      if(c+1<SIZE && board[r*SIZE+c+1]===v) return true;
      if(r+1<SIZE && board[(r+1)*SIZE+c]===v) return true;
    }
    return false;
  }
  function highestTier(board){ return Math.max.apply(null, board.concat([0])); }
  function idlePerSecond(board, forgeLevel){
    var sum=0; board.forEach(function(t){ if(t) sum+=Math.pow(2,t-1); });
    return Math.floor(sum * (1 + 0.25*((forgeLevel||1)-1)));
  }
  function upgradeCost(level){ return Math.floor(100*Math.pow(1.8, level-1)); }
  function offlineEarnings(board, forgeLevel, seconds){
    var capped=Math.min(Math.max(seconds||0,0), 8*3600);
    return Math.floor(idlePerSecond(board,forgeLevel)*capped*0.5);
  }
  function newGame(rng){
    var b=emptyBoard(); spawn(b,rng,1); spawn(b,rng,1);
    return {board:b, coins:0, score:0, forgeLevel:1, moves:0, best:0, lastSeen:Date.now(), rewardedUsed:0};
  }
  function serialize(s){ return JSON.stringify(s); }
  function deserialize(text){
    try{ var s=JSON.parse(text);
      if(!s||!Array.isArray(s.board)||s.board.length!==16) return null;
      if(s.board.some(function(v){return !Number.isInteger(v)||v<0||v>MAX_TIER;})) return null;
      ['coins','score','forgeLevel','moves','best'].forEach(function(k){ if(typeof s[k]!=='number'||s[k]<0) s[k]=k==='forgeLevel'?1:0; });
      return s;
    }catch(e){ return null; }
  }
  var api={SIZE:SIZE,MAX_TIER:MAX_TIER,NAMES:NAMES,ICONS:ICONS,emptyBoard:emptyBoard,emptyCells:emptyCells,spawn:spawn,slideLine:slideLine,move:move,canMove:canMove,highestTier:highestTier,idlePerSecond:idlePerSecond,upgradeCost:upgradeCost,offlineEarnings:offlineEarnings,newGame:newGame,serialize:serialize,deserialize:deserialize};
  if(typeof module!=='undefined'&&module.exports) module.exports=api;
  root.OrbitalForge=api;
})(typeof window!=='undefined'?window:globalThis);
