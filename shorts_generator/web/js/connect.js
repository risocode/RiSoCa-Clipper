async function loadConnectPage(){
  const root=$('connectAccounts');
  const message=$('connectMessage');
  try{
    const data=await request('/api/youtube/accounts');
    paintYouTubeConnection(data);
    root.replaceChildren();
    const accounts=data.accounts||[];
    if(!accounts.length){
      root.append(make('div','panel history-empty','Add the YouTube client id and secret to .env, then restart the dashboard.'));
      if(message)message.textContent='';
      return;
    }
    for(const account of accounts){
      const card=make('article','panel connect-card');
      if(account.channel_thumbnail){
        const photo=document.createElement('img');
        photo.alt='';
        photo.src=`/api/youtube/channel-image?account=${encodeURIComponent(account.id)}`;
        card.append(photo);
      }
      const info=make('div','');
      info.append(make('h3','',account.channel_title||account.label));
      const state=account.auth_error||(account.ready?(account.channel_title?'Connected':'Connected. Channel details need a new approval.'):'Needs sign-in');
      info.append(make('p','yt-note',state));
      if(account.channel_id)info.append(make('p','yt-note',`Channel ${account.channel_id}`));
      if(account.scope_note)info.append(make('p','yt-note',account.scope_note));
      const actions=make('div','');
      if(!account.ready){
        const link=make('a','btn',`Connect ${account.label}`);
        link.href=`/api/youtube/connect?account=${encodeURIComponent(account.id)}`;
        actions.append(link);
      }else{
        const button=make('button','btn','Disconnect');
        button.type='button';
        button.addEventListener('click',()=>disconnectYouTube(account.id,button));
        actions.append(button);
      }
      card.append(info,actions);
      root.append(card);
    }
    const add=make('a','btn','Connect another channel');
    add.href='/api/youtube/connect?account=new';
    root.append(add);
    if(message)message.textContent='Each channel keeps its own sign-in and upload status. The clips stay in this project. RiSoCa Clipper never asks for your Google password.';
  }catch(e){
    root.replaceChildren(make('div','panel history-empty',e.message||'The YouTube accounts could not be loaded.'));
  }
}

async function disconnectYouTube(account,button){
  button.disabled=true;
  try{
    const data=await request('/api/youtube/disconnect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({account})});
    paintYouTubeConnection(data);
    notify('YouTube account disconnected');
    await loadConnectPage();
  }catch(e){
    notify(e.message||'Could not disconnect that account');
    button.disabled=false;
  }
}

async function retryYouTubeClip(clip){
  if(youtubeBusy)return;
  syncSchedulerEdits();
  const current=schedulerClips.find(item=>String(item.job_id)===String(clip.job_id)&&Number(item.index)===Number(clip.index))||clip;
  const when=new Date(current.publish_at);
  if(Number.isNaN(when.getTime())){notify('Enter a publish time for this clip.',8000);return}
  const tags=Array.isArray(current.tags)?current.tags:String(current.tags||'').split(',');
  youtubeBusy=true;
  const unlock=lockYouTubeButtons();
  try{
    await request('/api/youtube/schedule',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({clips:[{job_id:current.job_id,index:Number(current.index),title:current.title,description:current.description,tags:tags.map(tag=>String(tag).trim()).filter(Boolean),publish_at:when.toISOString(),account_id:current.youtube_account_id||''}]})});
    notify('Retry sent');
    await loadYouTubeQueue();
  }catch(e){
    notify(e.message||'YouTube did not accept this clip',8000);
  }finally{
    youtubeBusy=false;
    unlock();
  }
}
