import {useState} from 'react'
import {Button} from '../../ui/button'

export function AgentKey({credential,dynamic,app,done,finish='Done'}){
  const [status,setStatus]=useState('')
  const endpoint=location.origin+'/ops/mcp'
  const remote=!['127.0.0.1','localhost'].includes(location.hostname)
  const env='export EA_MCP_GATEWAY='+endpoint+'\nexport EA_MCP_KEY='+credential
  return <>
    <h2>Connect your {app?'app':'agent'}</h2>
    <p>Use the Python SDK or any MCP client with Streamable HTTP and a Bearer header. {app?'Your app can use this key each time it starts. Each connection is a process of its own.':'This key opens one session. Connect within 5 minutes.'} Each new access request waits up to 45 seconds for your approval{app?', unless you approved that read for every process of the app':''}. A denial or a timeout refuses that read until you choose Ask again under Access. The other reads go on.</p>
    <code>{endpoint}</code>
    <details><summary>{app?'Show connection key':'Show one-time connection key'}</summary><pre>{credential}</pre></details>
    <p>{app&&'The key is shown once. '}{remote?'Install the client where your app runs':'Install from the repository root'} and provide the environment to your {app?'app':'agent'} process only. Keep the key out of code, prompts and shell history.</p>
    <pre>{remote?'python3 -m pip install "git+https://github.com/tyree88/jitaa#subdirectory=sdk/python"':'python3 -m pip install ./sdk/python'}</pre>
    {dynamic&&<p>Give your agent the task in your app. Use tools/list for connected MCP reads. For Kubernetes, call discover_workloads and pass the returned source and UID to the read tool.</p>}
    <pre>{'from jitaa_client import Agent\n\nwith Agent() as agent:\n    tools = agent.list_tools()'+
      (dynamic?'\n    # Register these tools in your agent loop.\n    for tool in tools:\n        print(tool["name"], tool["inputSchema"])':'\n    result = agent.call_tool(tools[0]["name"])')}</pre>
    <div className="opButtons">
      <Button onClick={async()=>{
        try{await navigator.clipboard.writeText(env);setStatus('Copied EA_MCP_GATEWAY and EA_MCP_KEY')}
        catch{setStatus('Set EA_MCP_GATEWAY and EA_MCP_KEY with the endpoint and key above.')}
      }}>Copy environment</Button>
      <Button kind="primary" onClick={done}>{finish}</Button>
    </div>
    <p role="status">{status}</p>
  </>
}
