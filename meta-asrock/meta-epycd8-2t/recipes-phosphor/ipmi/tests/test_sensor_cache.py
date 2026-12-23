"""Run the SDR cache condition with the BMC clock near its boot epoch."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


class SensorCacheTests(unittest.TestCase):
    def test_cold_cache_and_normal_expiry(self):
        patch = (Path(__file__).resolve().parents[1] / 'phosphor-ipmi-host' /
                 '0002-Fill-empty-sensor-cache-on-first-lookup.patch')
        code = ''.join(line[1:] for line in patch.read_text().splitlines(True)
                       if line.startswith('+') and not line.startswith('+++'))
        code = code.replace('std::chrono::steady_clock::now()', 'now')
        source = '''
#include <cassert>
#include <chrono>
#include <map>
using namespace std::chrono;
using Time = steady_clock::time_point;

bool fetch(const std::map<int, Time>& updateTimeMap, Time now, int updatePeriod)
{
    auto updateFind = updateTimeMap.find(1);
''' + code + '''
        return true;
    return false;
}

int main()
{
    auto boot = Time{};
    for (int delay : {10, 60})
    {
        auto updated = boot + 5s;
        std::map<int, Time> timestamps = {{2, updated}};
        assert(fetch({}, boot, delay));
        assert(fetch(timestamps, updated, delay));
        timestamps[1] = updated;
        assert(!fetch(timestamps, updated, delay));
        assert(!fetch(timestamps, updated + seconds(delay), delay));
        assert(fetch(timestamps, updated + seconds(delay + 1), delay));
    }
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / 'cache'
            subprocess.run([*shlex.split(os.environ.get('CXX', 'c++')), '-std=c++23',
                            '-Wall', '-Wextra', '-Werror', '-UNDEBUG', '-x', 'c++', '-',
                            '-o', binary], input=source, text=True, check=True)
            subprocess.run([binary], check=True)
