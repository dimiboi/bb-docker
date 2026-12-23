# Run from this directory on the Docker host before building.
import sys,pathlib
s=pathlib.Path('../security/loader/policy').read_text().replace('bb-box-nested-v1','bb-rootless-v1')
s=s.replace("  deny @{PROC}/sys/[^k]** w,","")
s=s[:s.rindex("}")]
s+="  deny @{PROC}/{acpi,asound,interrupts,keys,latency_stats,sched_debug,scsi,timer_list,timer_stats}{,/**} rwklx,\n"
s+="  deny /sys/devices/system/cpu/cpu*/thermal_throttle{,/**} rwklx,\n"
s+="  deny @{PROC}/{bus,fs,irq}{,/**} wkl,\n"
def deny_except(prefix,allowed):
 global s
 chars=sorted({x[0] for x in allowed if x})
 if not chars:
  s+='  deny '+prefix+'?** wkl,\n'
  return
 s+='  deny '+prefix+'[^'+''.join(chars)+']** wkl,\n'
 for c in chars:
  rest=[x[1:] for x in allowed if x.startswith(c)]
  if '' not in rest:s+='  deny '+prefix+c+' wkl,\n'
  deny_except(prefix+c,rest)
deny_except('@{PROC}/sys/',['net/ipv4/ip_unprivileged_port_start','net/ipv6/conf/eth0/disable_ipv6'])
pathlib.Path('loader/policy').write_text(s+'}\n')
import json
d=json.load(open('../security/seccomp.json'))
for name,nums in {'clone':[0x10021011],'unshare':[0,0x20000,0x20200,0x6e020080,0x6c020080,0x2e020080,0x200,0x40000000,0x6e020000],'setns':[0x20000,0x10000000,0x40000000,0x20000000,0x04000000,0x08000000,0x02000000,0x80]}.items():
 for num in nums:
  d["syscalls"].append(dict(names=[name],action='SCMP_ACT_ALLOW',args=[dict(index=1 if name=="setns" else 0,value=num,op="SCMP_CMP_EQ")]))
d["syscalls"].append(dict(names=['sethostname'],action='SCMP_ACT_ALLOW'))
pathlib.Path('seccomp.json').write_text(json.dumps(d,indent=2)+'\n')
