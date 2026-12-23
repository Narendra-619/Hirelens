import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.services import code_runner, quiz_generator, quiz_service
from backend.services.code_executor import SUPPORTED_LANGUAGES
from backend.services.code_runner import execute_code_submission


ALL_DOMAINS = [
    "Cloud & DevOps",
    "Cybersecurity",
    "Data Science",
    "AI / ML",
    "Full Stack Development",
]

CANONICAL_LANGUAGES = ("python", "javascript", "java", "cpp", "c")

FIVE_TYPE_CONTRACT = {"int", "bool", "str", "list[int]", "list[str]"}


def _parse_python_signature(py_starter: str) -> tuple[list[str], str]:
    header = py_starter.splitlines()[0]
    assert "->" in header, f"Missing return annotation: {header}"
    ret_type = header.split("->", 1)[1].rstrip(":").strip().lower().replace(" ", "")
    params_blob = header.split("(", 1)[1].rsplit(")", 1)[0]
    param_types = []
    for part in params_blob.split(","):
        if ":" in part:
            param_types.append(part.split(":", 1)[1].strip().lower().replace(" ", ""))
    return param_types, ret_type


# Reference solutions for every bank problem (all 5 languages per problem).
REFERENCE_SOLUTIONS: dict[tuple[str, str], dict[str, str]] = {
    ("Cloud & DevOps", "code_1"): {
        "python": """def solution(logs: list[str], threshold_ms: int) -> list[str]:
    ips = set()
    for entry in logs:
        parts = entry.split()
        if len(parts) < 3:
            continue
        ip, status, lat = parts[0], int(parts[1]), int(parts[2])
        if status >= 500 or lat > threshold_ms:
            ips.add(ip)
    return sorted(ips)
""",
        "javascript": """function solution(logs, threshold_ms) {
    const ips = new Set();
    for (const entry of logs || []) {
        const parts = entry.trim().split(/\\s+/);
        if (parts.length < 3) continue;
        const status = Number(parts[1]);
        const lat = Number(parts[2]);
        if (status >= 500 || lat > threshold_ms) ips.add(parts[0]);
    }
    return Array.from(ips).sort();
}
""",
        "java": """import java.util.*;

class Solution {
    public String[] solution(String[] logs, int threshold_ms) {
        TreeSet<String> ips = new TreeSet<>();
        if (logs != null) {
            for (String entry : logs) {
                String[] parts = entry.trim().split("\\\\s+");
                if (parts.length < 3) continue;
                int status = Integer.parseInt(parts[1]);
                int lat = Integer.parseInt(parts[2]);
                if (status >= 500 || lat > threshold_ms) ips.add(parts[0]);
            }
        }
        return ips.toArray(new String[0]);
    }
}
""",
        "cpp": """#include <algorithm>
#include <set>
#include <sstream>
#include <string>
#include <vector>
using namespace std;

class Solution {
public:
    vector<string> solution(vector<string>& logs, int threshold_ms) {
        set<string> ips;
        for (const auto& entry : logs) {
            istringstream iss(entry);
            string ip;
            int status = 0, lat = 0;
            if (iss >> ip >> status >> lat) {
                if (status >= 500 || lat > threshold_ms) ips.insert(ip);
            }
        }
        return vector<string>(ips.begin(), ips.end());
    }
};
""",
        "c": """#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int cmp_str_ptr(const void* a, const void* b) {
    const char* sa = *(const char* const*)a;
    const char* sb = *(const char* const*)b;
    return strcmp(sa, sb);
}

char** solution(char** logs, int logsSize, int threshold_ms, int* returnSize) {
    char** out = (char**)malloc(sizeof(char*) * (logsSize > 0 ? logsSize : 1));
    int count = 0;
    for (int i = 0; i < logsSize; i++) {
        char ip[128];
        int status = 0, lat = 0;
        if (sscanf(logs[i], "%127s %d %d", ip, &status, &lat) == 3) {
            if (status >= 500 || lat > threshold_ms) {
                int dup = 0;
                for (int j = 0; j < count; j++) {
                    if (strcmp(out[j], ip) == 0) { dup = 1; break; }
                }
                if (!dup) {
                    size_t len = strlen(ip) + 1;
                    out[count] = (char*)malloc(len);
                    memcpy(out[count], ip, len);
                    count++;
                }
            }
        }
    }
    if (count > 1) qsort(out, count, sizeof(char*), cmp_str_ptr);
    *returnSize = count;
    return out;
}
""",
    },
    ("Cloud & DevOps", "code_2"): {
        "python": """def solution(node_capacities: list[int], pod_requests: list[int]) -> int:
    caps = sorted(node_capacities)
    scheduled = 0
    for req in pod_requests:
        for i, c in enumerate(caps):
            if c >= req:
                caps.pop(i)
                scheduled += 1
                break
    return scheduled
""",
        "javascript": """function solution(node_capacities, pod_requests) {
    const caps = [...(node_capacities || [])];
    const used = new Array(caps.length).fill(false);
    let scheduled = 0;
    for (const req of pod_requests || []) {
        let bestIdx = -1;
        for (let i = 0; i < caps.length; i++) {
            if (!used[i] && caps[i] >= req && (bestIdx === -1 || caps[i] < caps[bestIdx])) {
                bestIdx = i;
            }
        }
        if (bestIdx !== -1) {
            used[bestIdx] = true;
            scheduled++;
        }
    }
    return scheduled;
}
""",
        "java": """class Solution {
    public int solution(int[] node_capacities, int[] pod_requests) {
        boolean[] used = new boolean[node_capacities.length];
        int scheduled = 0;
        for (int req : pod_requests) {
            int bestIdx = -1;
            for (int i = 0; i < node_capacities.length; i++) {
                if (!used[i] && node_capacities[i] >= req && (bestIdx == -1 || node_capacities[i] < node_capacities[bestIdx])) {
                    bestIdx = i;
                }
            }
            if (bestIdx != -1) {
                used[bestIdx] = true;
                scheduled++;
            }
        }
        return scheduled;
    }
}
""",
        "cpp": """#include <vector>
using namespace std;

class Solution {
public:
    int solution(vector<int>& node_capacities, vector<int>& pod_requests) {
        vector<bool> used(node_capacities.size(), false);
        int scheduled = 0;
        for (int req : pod_requests) {
            int bestIdx = -1;
            for (int i = 0; i < (int)node_capacities.size(); i++) {
                if (!used[i] && node_capacities[i] >= req && (bestIdx == -1 || node_capacities[i] < node_capacities[bestIdx])) {
                    bestIdx = i;
                }
            }
            if (bestIdx != -1) {
                used[bestIdx] = true;
                scheduled++;
            }
        }
        return scheduled;
    }
};
""",
        "c": """#include <stdlib.h>

int solution(int* node_capacities, int node_capacitiesSize, int* pod_requests, int pod_requestsSize) {
    int* used = (int*)calloc((size_t)(node_capacitiesSize > 0 ? node_capacitiesSize : 1), sizeof(int));
    int scheduled = 0;
    for (int p = 0; p < pod_requestsSize; p++) {
        int req = pod_requests[p];
        int best = -1;
        for (int i = 0; i < node_capacitiesSize; i++) {
            if (!used[i] && node_capacities[i] >= req && (best == -1 || node_capacities[i] < node_capacities[best])) best = i;
        }
        if (best != -1) {
            used[best] = 1;
            scheduled++;
        }
    }
    free(used);
    return scheduled;
}
""",
    },
    ("Cybersecurity", "code_1"): {
        "python": """def solution(attempts: list[str]) -> list[str]:
    chains = {}
    flagged = set()
    for item in attempts:
        parts = item.split()
        if len(parts) < 3:
            continue
        ts, ip, status = int(parts[0]), parts[1], parts[2]
        if status != "FAILURE":
            chains[ip] = []
            continue
        seq = chains.setdefault(ip, [])
        seq.append(ts)
        if len(seq) >= 3 and seq[-1] - seq[-3] <= 60:
            flagged.add(ip)
    return sorted(flagged)
""",
        "javascript": """function solution(attempts) {
    const chains = new Map();
    const flagged = new Set();
    for (const item of attempts || []) {
        const parts = item.trim().split(/\\s+/);
        if (parts.length < 3) continue;
        const ts = Number(parts[0]);
        const ip = parts[1];
        const status = parts[2];
        if (status !== 'FAILURE') {
            chains.set(ip, []);
            continue;
        }
        const seq = chains.get(ip) || [];
        seq.push(ts);
        chains.set(ip, seq);
        if (seq.length >= 3 && seq[seq.length - 1] - seq[seq.length - 3] <= 60) {
            flagged.add(ip);
        }
    }
    return Array.from(flagged).sort();
}
""",
        "java": """import java.util.*;

class Solution {
    public String[] solution(String[] attempts) {
        Map<String, List<Integer>> chains = new HashMap<>();
        TreeSet<String> flagged = new TreeSet<>();
        for (String item : attempts) {
            String[] parts = item.trim().split("\\\\s+");
            if (parts.length < 3) continue;
            int ts = Integer.parseInt(parts[0]);
            String ip = parts[1];
            String status = parts[2];
            if (!"FAILURE".equals(status)) {
                chains.put(ip, new ArrayList<>());
                continue;
            }
            List<Integer> seq = chains.computeIfAbsent(ip, k -> new ArrayList<>());
            seq.add(ts);
            int n = seq.size();
            if (n >= 3 && seq.get(n - 1) - seq.get(n - 3) <= 60) flagged.add(ip);
        }
        return flagged.toArray(new String[0]);
    }
}
""",
        "cpp": """#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>
using namespace std;

class Solution {
public:
    vector<string> solution(vector<string>& attempts) {
        map<string, vector<int>> chains;
        set<string> flagged;
        for (const auto& item : attempts) {
            istringstream iss(item);
            int ts = 0;
            string ip, status;
            if (iss >> ts >> ip >> status) {
                if (status != "FAILURE") {
                    chains[ip].clear();
                    continue;
                }
                auto& seq = chains[ip];
                seq.push_back(ts);
                int n = (int)seq.size();
                if (n >= 3 && seq[n - 1] - seq[n - 3] <= 60) flagged.insert(ip);
            }
        }
        return vector<string>(flagged.begin(), flagged.end());
    }
};
""",
        "c": """#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int cmp_str(const void* a, const void* b) {
    return strcmp(*(const char* const*)a, *(const char* const*)b);
}

char** solution(char** attempts, int attemptsSize, int* returnSize) {
    typedef struct { char ip[64]; int ts[256]; int len; int flagged; } Track;
    Track* tracks = (Track*)calloc((size_t)(attemptsSize > 0 ? attemptsSize : 1), sizeof(Track));
    int n_tracks = 0;
    for (int i = 0; i < attemptsSize; i++) {
        int ts = 0; char ip[64]; char status[32];
        if (sscanf(attempts[i], "%d %63s %31s", &ts, ip, status) == 3) {
            int idx = -1;
            for (int j = 0; j < n_tracks; j++) {
                if (strcmp(tracks[j].ip, ip) == 0) { idx = j; break; }
            }
            if (idx == -1) {
                idx = n_tracks++;
                strcpy(tracks[idx].ip, ip);
            }
            if (strcmp(status, "FAILURE") != 0) {
                tracks[idx].len = 0;
            } else {
                tracks[idx].ts[tracks[idx].len++] = ts;
                int L = tracks[idx].len;
                if (L >= 3 && tracks[idx].ts[L - 1] - tracks[idx].ts[L - 3] <= 60) {
                    tracks[idx].flagged = 1;
                }
            }
        }
    }
    char** out = (char**)malloc(sizeof(char*) * (n_tracks > 0 ? n_tracks : 1));
    int cnt = 0;
    for (int i = 0; i < n_tracks; i++) {
        if (tracks[i].flagged) {
            size_t len = strlen(tracks[i].ip) + 1;
            out[cnt] = (char*)malloc(len);
            memcpy(out[cnt], tracks[i].ip, len);
            cnt++;
        }
    }
    free(tracks);
    if (cnt > 1) qsort(out, cnt, sizeof(char*), cmp_str);
    *returnSize = cnt;
    return out;
}
""",
    },
    ("Cybersecurity", "code_2"): {
        "python": """def solution(path: str) -> str:
    stack = []
    for part in path.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if stack:
                stack.pop()
        else:
            stack.append(part)
    return "/" + "/".join(stack)
""",
        "javascript": """function solution(path) {
    const stack = [];
    for (const part of String(path || '').split('/')) {
        if (!part || part === '.') continue;
        if (part === '..') {
            if (stack.length) stack.pop();
        } else {
            stack.push(part);
        }
    }
    return '/' + stack.join('/');
}
""",
        "java": """import java.util.*;

class Solution {
    public String solution(String path) {
        Deque<String> stack = new ArrayDeque<>();
        for (String part : path.split("/")) {
            if (part.isEmpty() || ".".equals(part)) continue;
            if ("..".equals(part)) {
                if (!stack.isEmpty()) stack.removeLast();
            } else {
                stack.addLast(part);
            }
        }
        return "/" + String.join("/", stack);
    }
}
""",
        "cpp": """#include <sstream>
#include <string>
#include <vector>
using namespace std;

class Solution {
public:
    string solution(string path) {
        vector<string> st;
        stringstream ss(path);
        string part;
        while (getline(ss, part, '/')) {
            if (part.empty() || part == ".") continue;
            if (part == "..") {
                if (!st.empty()) st.pop_back();
            } else {
                st.push_back(part);
            }
        }
        if (st.empty()) return "/";
        string out;
        for (const auto& p : st) out += "/" + p;
        return out;
    }
};
""",
        "c": """#include <stdlib.h>
#include <string.h>

char* solution(char* path) {
    size_t n = strlen(path);
    char* copy = (char*)malloc(n + 1);
    memcpy(copy, path, n + 1);
    char** parts = (char**)malloc(sizeof(char*) * (n + 1));
    int top = 0;
    char* p = copy;
    while (*p) {
        while (*p == '/') p++;
        if (!*p) break;
        char* start = p;
        while (*p && *p != '/') p++;
        if (*p) *p++ = '\\0';
        if (strcmp(start, ".") == 0) continue;
        if (strcmp(start, "..") == 0) {
            if (top > 0) top--;
        } else {
            parts[top++] = start;
        }
    }
    char* out = (char*)malloc(n + 4);
    if (top == 0) {
        strcpy(out, "/");
    } else {
        out[0] = '\\0';
        for (int i = 0; i < top; i++) {
            strcat(out, "/");
            strcat(out, parts[i]);
        }
    }
    free(parts);
    free(copy);
    return out;
}
""",
    },
    ("Data Science", "code_1"): {
        "python": """def solution(readings: list[int]) -> list[int]:
    n = len(readings)
    if all(x == -1 for x in readings):
        return list(readings)
    res = list(readings)
    for i in range(n):
        if res[i] != -1:
            continue
        left = next((readings[j] for j in range(i - 1, -1, -1) if readings[j] != -1), None)
        right = next((readings[j] for j in range(i + 1, n) if readings[j] != -1), None)
        if left is not None and right is not None:
            res[i] = (left + right) // 2
        elif left is not None:
            res[i] = left
        elif right is not None:
            res[i] = right
    return res
""",
        "javascript": """function solution(readings) {
    if (!readings || readings.every((v) => v === -1)) return [...(readings || [])];
    return readings.map((val, i) => {
        if (val !== -1) return val;
        let left = null;
        for (let j = i - 1; j >= 0; j--) if (readings[j] !== -1) { left = readings[j]; break; }
        let right = null;
        for (let j = i + 1; j < readings.length; j++) if (readings[j] !== -1) { right = readings[j]; break; }
        if (left !== null && right !== null) return Math.floor((left + right) / 2);
        return left !== null ? left : right;
    });
}
""",
        "java": """class Solution {
    public int[] solution(int[] readings) {
        int n = readings.length;
        int[] out = new int[n];
        for (int i = 0; i < n; i++) {
            if (readings[i] != -1) { out[i] = readings[i]; continue; }
            Integer left = null, right = null;
            for (int j = i - 1; j >= 0; j--) if (readings[j] != -1) { left = readings[j]; break; }
            for (int j = i + 1; j < n; j++) if (readings[j] != -1) { right = readings[j]; break; }
            if (left != null && right != null) out[i] = (left + right) / 2;
            else if (left != null) out[i] = left;
            else if (right != null) out[i] = right;
            else out[i] = -1;
        }
        return out;
    }
}
""",
        "cpp": """#include <vector>
using namespace std;

class Solution {
public:
    vector<int> solution(vector<int>& readings) {
        int n = (int)readings.size();
        vector<int> out = readings;
        for (int i = 0; i < n; i++) {
            if (readings[i] != -1) continue;
            int hasL = 0, hasR = 0, L = 0, R = 0;
            for (int j = i - 1; j >= 0; j--) if (readings[j] != -1) { hasL = 1; L = readings[j]; break; }
            for (int j = i + 1; j < n; j++) if (readings[j] != -1) { hasR = 1; R = readings[j]; break; }
            if (hasL && hasR) out[i] = (L + R) / 2;
            else if (hasL) out[i] = L;
            else if (hasR) out[i] = R;
        }
        return out;
    }
};
""",
        "c": """#include <stdlib.h>

int* solution(int* readings, int readingsSize, int* returnSize) {
    int* out = (int*)malloc(sizeof(int) * (readingsSize > 0 ? readingsSize : 1));
    for (int i = 0; i < readingsSize; i++) {
        if (readings[i] != -1) { out[i] = readings[i]; continue; }
        int hasL = 0, hasR = 0, L = 0, R = 0;
        for (int j = i - 1; j >= 0; j--) if (readings[j] != -1) { hasL = 1; L = readings[j]; break; }
        for (int j = i + 1; j < readingsSize; j++) if (readings[j] != -1) { hasR = 1; R = readings[j]; break; }
        if (hasL && hasR) out[i] = (L + R) / 2;
        else if (hasL) out[i] = L;
        else if (hasR) out[i] = R;
        else out[i] = -1;
    }
    *returnSize = readingsSize;
    return out;
}
""",
    },
    ("Data Science", "code_2"): {
        "python": """def solution(logs: list[str]) -> list[str]:
    users = set()
    for entry in logs:
        parts = entry.split()
        if len(parts) < 3:
            continue
        uid, s_day, a_day = parts[0], int(parts[1]), int(parts[2])
        if 1 <= a_day - s_day <= 30:
            users.add(uid)
    return sorted(users)
""",
        "javascript": """function solution(logs) {
    const users = new Set();
    for (const entry of logs || []) {
        const parts = entry.trim().split(/\\s+/);
        if (parts.length < 3) continue;
        const diff = Number(parts[2]) - Number(parts[1]);
        if (diff >= 1 && diff <= 30) users.add(parts[0]);
    }
    return Array.from(users).sort();
}
""",
        "java": """import java.util.*;

class Solution {
    public String[] solution(String[] logs) {
        TreeSet<String> users = new TreeSet<>();
        for (String entry : logs) {
            String[] parts = entry.trim().split("\\\\s+");
            if (parts.length < 3) continue;
            int diff = Integer.parseInt(parts[2]) - Integer.parseInt(parts[1]);
            if (diff >= 1 && diff <= 30) users.add(parts[0]);
        }
        return users.toArray(new String[0]);
    }
}
""",
        "cpp": """#include <set>
#include <sstream>
#include <string>
#include <vector>
using namespace std;

class Solution {
public:
    vector<string> solution(vector<string>& logs) {
        set<string> users;
        for (const auto& entry : logs) {
            istringstream iss(entry);
            string uid;
            int s = 0, a = 0;
            if (iss >> uid >> s >> a) {
                int diff = a - s;
                if (diff >= 1 && diff <= 30) users.insert(uid);
            }
        }
        return vector<string>(users.begin(), users.end());
    }
};
""",
        "c": """#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int cmp_s(const void* a, const void* b) {
    return strcmp(*(const char* const*)a, *(const char* const*)b);
}

char** solution(char** logs, int logsSize, int* returnSize) {
    char** out = (char**)malloc(sizeof(char*) * (logsSize > 0 ? logsSize : 1));
    int cnt = 0;
    for (int i = 0; i < logsSize; i++) {
        char uid[64]; int s = 0, a = 0;
        if (sscanf(logs[i], "%63s %d %d", uid, &s, &a) == 3) {
            int diff = a - s;
            if (diff >= 1 && diff <= 30) {
                int dup = 0;
                for (int j = 0; j < cnt; j++) if (strcmp(out[j], uid) == 0) { dup = 1; break; }
                if (!dup) {
                    size_t len = strlen(uid) + 1;
                    out[cnt] = (char*)malloc(len);
                    memcpy(out[cnt], uid, len);
                    cnt++;
                }
            }
        }
    }
    if (cnt > 1) qsort(out, cnt, sizeof(char*), cmp_s);
    *returnSize = cnt;
    return out;
}
""",
    },
    ("AI / ML", "code_1"): {
        "python": """def solution(query: list[int], candidates: list[str], k: int) -> list[int]:
    scored = []
    for idx, item in enumerate(candidates):
        vec = [int(x) for x in item.split()]
        dot = sum(a * b for a, b in zip(query, vec))
        scored.append((-dot, idx))
    scored.sort()
    top = [idx for _, idx in scored[: min(k, len(scored))]]
    return sorted(top)
""",
        "javascript": """function solution(query, candidates, k) {
    const scored = (candidates || []).map((item, idx) => {
        const vec = item.trim().split(/\\s+/).map(Number);
        let dot = 0;
        for (let i = 0; i < query.length; i++) dot += query[i] * (vec[i] || 0);
        return { dot, idx };
    });
    scored.sort((a, b) => (b.dot !== a.dot ? b.dot - a.dot : a.idx - b.idx));
    return scored.slice(0, Math.min(k, scored.length)).map((x) => x.idx).sort((a, b) => a - b);
}
""",
        "java": """import java.util.*;

class Solution {
    public int[] solution(int[] query, String[] candidates, int k) {
        int n = candidates.length;
        Integer[] order = new Integer[n];
        long[] dots = new long[n];
        for (int i = 0; i < n; i++) {
            order[i] = i;
            String[] parts = candidates[i].trim().split("\\\\s+");
            long dot = 0;
            for (int j = 0; j < query.length && j < parts.length; j++) {
                dot += (long) query[j] * Long.parseLong(parts[j]);
            }
            dots[i] = dot;
        }
        Arrays.sort(order, (a, b) -> {
            if (dots[b] != dots[a]) return Long.compare(dots[b], dots[a]);
            return Integer.compare(a, b);
        });
        int take = Math.min(k, n);
        int[] out = new int[take];
        for (int i = 0; i < take; i++) out[i] = order[i];
        Arrays.sort(out);
        return out;
    }
}
""",
        "cpp": """#include <algorithm>
#include <sstream>
#include <string>
#include <vector>
using namespace std;

class Solution {
public:
    vector<int> solution(vector<int>& query, vector<string>& candidates, int k) {
        int n = (int)candidates.size();
        vector<pair<long long, int>> scored;
        for (int i = 0; i < n; i++) {
            istringstream iss(candidates[i]);
            long long dot = 0;
            for (int j = 0; j < (int)query.size(); j++) {
                long long v = 0;
                if (iss >> v) dot += (long long)query[j] * v;
            }
            scored.push_back({-dot, i});
        }
        sort(scored.begin(), scored.end());
        int take = min(k, n);
        vector<int> out;
        for (int i = 0; i < take; i++) out.push_back(scored[i].second);
        sort(out.begin(), out.end());
        return out;
    }
};
""",
        "c": """#include <stdio.h>
#include <stdlib.h>

typedef struct { long long dot; int idx; } ScoredIdx;

static int cmp_scored(const void* a, const void* b) {
    const ScoredIdx* sa = (const ScoredIdx*)a;
    const ScoredIdx* sb = (const ScoredIdx*)b;
    if (sb->dot != sa->dot) return (sb->dot > sa->dot) ? 1 : -1;
    return sa->idx - sb->idx;
}

static int cmp_int(const void* a, const void* b) {
    return (*(const int*)a) - (*(const int*)b);
}

int* solution(int* query, int querySize, char** candidates, int candidatesSize, int k, int* returnSize) {
    int n = candidatesSize;
    ScoredIdx* arr = (ScoredIdx*)malloc(sizeof(ScoredIdx) * (n > 0 ? n : 1));
    for (int i = 0; i < n; i++) {
        const char* p = candidates[i];
        long long dot = 0;
        for (int j = 0; j < querySize; j++) {
            char* endptr = NULL;
            long v = strtol(p, &endptr, 10);
            if (endptr == p) break;
            dot += (long long)query[j] * (long long)v;
            p = endptr;
        }
        arr[i].dot = dot;
        arr[i].idx = i;
    }
    qsort(arr, n, sizeof(ScoredIdx), cmp_scored);
    int take = k < n ? k : n;
    if (take < 0) take = 0;
    int* out = (int*)malloc(sizeof(int) * (take > 0 ? take : 1));
    for (int i = 0; i < take; i++) out[i] = arr[i].idx;
    if (take > 1) qsort(out, take, sizeof(int), cmp_int);
    free(arr);
    *returnSize = take;
    return out;
}
""",
    },
    ("AI / ML", "code_2"): {
        "python": """def solution(tokens: list[int], chunk_size: int, overlap: int) -> list[str]:
    if not tokens:
        return []
    step = max(1, chunk_size - overlap)
    out = []
    idx = 0
    while idx < len(tokens):
        chunk = tokens[idx : idx + chunk_size]
        out.append(" ".join(str(x) for x in chunk))
        if idx + chunk_size >= len(tokens):
            break
        idx += step
    return out
""",
        "javascript": """function solution(tokens, chunk_size, overlap) {
    if (!tokens || tokens.length === 0) return [];
    const step = Math.max(1, chunk_size - overlap);
    const out = [];
    let idx = 0;
    while (idx < tokens.length) {
        out.push(tokens.slice(idx, idx + chunk_size).join(' '));
        if (idx + chunk_size >= tokens.length) break;
        idx += step;
    }
    return out;
}
""",
        "java": """import java.util.*;

class Solution {
    public String[] solution(int[] tokens, int chunk_size, int overlap) {
        if (tokens == null || tokens.length == 0) return new String[0];
        int step = Math.max(1, chunk_size - overlap);
        List<String> out = new ArrayList<>();
        int idx = 0;
        while (idx < tokens.length) {
            int end = Math.min(tokens.length, idx + chunk_size);
            StringBuilder sb = new StringBuilder();
            for (int i = idx; i < end; i++) {
                if (i > idx) sb.append(' ');
                sb.append(tokens[i]);
            }
            out.add(sb.toString());
            if (end >= tokens.length) break;
            idx += step;
        }
        return out.toArray(new String[0]);
    }
}
""",
        "cpp": """#include <algorithm>
#include <string>
#include <vector>
using namespace std;

class Solution {
public:
    vector<string> solution(vector<int>& tokens, int chunk_size, int overlap) {
        vector<string> out;
        if (tokens.empty()) return out;
        int step = max(1, chunk_size - overlap);
        int idx = 0;
        int n = (int)tokens.size();
        while (idx < n) {
            int end = min(n, idx + chunk_size);
            string s;
            for (int i = idx; i < end; i++) {
                if (i > idx) s += " ";
                s += to_string(tokens[i]);
            }
            out.push_back(s);
            if (end >= n) break;
            idx += step;
        }
        return out;
    }
};
""",
        "c": """#include <stdio.h>
#include <stdlib.h>

char** solution(int* tokens, int tokensSize, int chunk_size, int overlap, int* returnSize) {
    if (tokensSize <= 0) {
        *returnSize = 0;
        return NULL;
    }
    int step = chunk_size - overlap;
    if (step < 1) step = 1;
    int cap = (tokensSize / step) + 2;
    char** out = (char**)malloc(sizeof(char*) * cap);
    int cnt = 0;
    int idx = 0;
    while (idx < tokensSize) {
        int end = idx + chunk_size;
        if (end > tokensSize) end = tokensSize;
        int len = end - idx;
        char* buf = (char*)malloc((size_t)(len * 16 + 4));
        int pos = 0;
        for (int i = idx; i < end; i++) {
            pos += sprintf(buf + pos, i == idx ? "%d" : " %d", tokens[i]);
        }
        out[cnt++] = buf;
        if (end >= tokensSize) break;
        idx += step;
    }
    *returnSize = cnt;
    return out;
}
""",
    },
    ("Full Stack Development", "code_1"): {
        "python": """def solution(nums: list[int], target: int) -> list[int]:
    seen = {}
    for i, x in enumerate(nums):
        want = target - x
        if want in seen:
            return [seen[want], i]
        seen[x] = i
    return []
""",
        "javascript": """function solution(nums, target) {
    const seen = new Map();
    for (let i = 0; i < nums.length; i++) {
        const want = target - nums[i];
        if (seen.has(want)) return [seen.get(want), i];
        seen.set(nums[i], i);
    }
    return [];
}
""",
        "java": """import java.util.*;

class Solution {
    public int[] solution(int[] nums, int target) {
        Map<Integer, Integer> seen = new HashMap<>();
        for (int i = 0; i < nums.length; i++) {
            int want = target - nums[i];
            if (seen.containsKey(want)) return new int[]{seen.get(want), i};
            seen.put(nums[i], i);
        }
        return new int[0];
    }
}
""",
        "cpp": """#include <unordered_map>
#include <vector>
using namespace std;

class Solution {
public:
    vector<int> solution(vector<int>& nums, int target) {
        unordered_map<int, int> seen;
        for (int i = 0; i < (int)nums.size(); i++) {
            int want = target - nums[i];
            auto it = seen.find(want);
            if (it != seen.end()) return {it->second, i};
            seen[nums[i]] = i;
        }
        return {};
    }
};
""",
        "c": """#include <stdlib.h>

int* solution(int* nums, int numsSize, int target, int* returnSize) {
    for (int i = 0; i < numsSize; i++) {
        for (int j = i + 1; j < numsSize; j++) {
            if ((long long)nums[i] + (long long)nums[j] == (long long)target) {
                int* out = (int*)malloc(sizeof(int) * 2);
                out[0] = i;
                out[1] = j;
                *returnSize = 2;
                return out;
            }
        }
    }
    *returnSize = 0;
    return NULL;
}
""",
    },
    ("Full Stack Development", "code_2"): {
        "python": """def solution(s: str) -> bool:
    pairs = {')': '(', ']': '[', '}': '{'}
    st = []
    for ch in s:
        if ch in '([{':
            st.append(ch)
        elif ch in pairs:
            if not st or st.pop() != pairs[ch]:
                return False
    return len(st) == 0
""",
        "javascript": """function solution(s) {
    const pairs = { ')': '(', ']': '[', '}': '{' };
    const st = [];
    for (const ch of s) {
        if (ch === '(' || ch === '[' || ch === '{') st.push(ch);
        else if (pairs[ch]) {
            if (!st.length || st.pop() !== pairs[ch]) return false;
        }
    }
    return st.length === 0;
}
""",
        "java": """import java.util.*;

class Solution {
    public boolean solution(String s) {
        Deque<Character> st = new ArrayDeque<>();
        for (int i = 0; i < s.length(); i++) {
            char ch = s.charAt(i);
            if (ch == '(' || ch == '[' || ch == '{') st.push(ch);
            else {
                if (st.isEmpty()) return false;
                char top = st.pop();
                if ((ch == ')' && top != '(') || (ch == ']' && top != '[') || (ch == '}' && top != '{')) {
                    return false;
                }
            }
        }
        return st.isEmpty();
    }
}
""",
        "cpp": """#include <string>
#include <vector>
using namespace std;

class Solution {
public:
    bool solution(string s) {
        vector<char> st;
        for (char ch : s) {
            if (ch == '(' || ch == '[' || ch == '{') st.push_back(ch);
            else {
                if (st.empty()) return false;
                char top = st.back();
                st.pop_back();
                if ((ch == ')' && top != '(') || (ch == ']' && top != '[') || (ch == '}' && top != '{')) return false;
            }
        }
        return st.empty();
    }
};
""",
        "c": """#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

bool solution(char* s) {
    size_t n = strlen(s);
    char* st = (char*)malloc(n + 1);
    int top = 0;
    for (size_t i = 0; i < n; i++) {
        char ch = s[i];
        if (ch == '(' || ch == '[' || ch == '{') {
            st[top++] = ch;
        } else {
            if (top == 0) { free(st); return false; }
            char open = st[--top];
            if ((ch == ')' && open != '(') || (ch == ']' && open != '[') || (ch == '}' && open != '{')) {
                free(st);
                return false;
            }
        }
    }
    free(st);
    return top == 0;
}
""",
    },
}


# ---------------------------------------------------------------------------
# R2-05: 5-type contract & live 5-language Docker verification on every bank problem
# ---------------------------------------------------------------------------


def test_r2_05_all_bank_coding_problems_obey_5_type_contract():
    for domain in ALL_DOMAINS:
        problems = quiz_service._build_role_coding_problems(domain)
        assert len(problems) == 2
        for prob in problems:
            param_types, ret_type = _parse_python_signature(prob["starter_code"]["python"])
            assert param_types, f"{domain}/{prob['id']} has empty params"
            for pt in param_types:
                assert pt in FIVE_TYPE_CONTRACT, f"{domain}/{prob['id']} unsupported param {pt}"
            assert ret_type in FIVE_TYPE_CONTRACT, f"{domain}/{prob['id']} unsupported return {ret_type}"


@pytest.mark.parametrize(
    ("domain", "problem_id", "language"),
    [
        (domain, prob_id, lang)
        for domain in ALL_DOMAINS
        for prob_id in ("code_1", "code_2")
        for lang in CANONICAL_LANGUAGES
    ],
)
def test_r2_05_bank_coding_problem_passes_all_5_languages(domain: str, problem_id: str, language: str):
    if not code_runner.code_execution_status().get("available"):
        pytest.skip("Docker sandbox runner is not available in this environment")
    prob = next(
        p for p in quiz_service._build_role_coding_problems(domain) if p["id"] == problem_id
    )
    all_cases = list(prob["test_cases"]) + list(prob["hidden_test_cases"])
    code = REFERENCE_SOLUTIONS[(domain, problem_id)][language]
    execution = execute_code_submission(
        language,
        code,
        all_cases,
        signature=prob.get("signature"),
    )
    results = execution.get("results") or []
    assert len(results) == len(all_cases)
    failures = [r for r in results if not r.get("passed")]
    assert not failures, f"{domain}/{problem_id} failed in {language}: {execution.get('error') or failures[0]}"


# ---------------------------------------------------------------------------
# R2-06: Prior-question stem prefix normalization for deduplication
# ---------------------------------------------------------------------------


def test_r2_06_prefixed_prior_stems_deprioritized_in_service_and_generator():
    pool = [
        {"id": "q1", "question": "Which command lists Docker containers?"},
        {"id": "q2", "question": "What does kubelet do on a node?"},
    ]
    prior = ["[mcq/Containers] Which command lists Docker containers?"]
    import random
    ordered = quiz_service._prioritize_unseen_bank_items(pool, prior, random.Random(7))
    assert ordered[0]["id"] == "q2"
    assert quiz_generator._normalize_question_stem(prior[0]) == "which command lists docker containers?"


# ---------------------------------------------------------------------------
# R2-07: Word-boundary domain resolution consistency
# ---------------------------------------------------------------------------


def test_r2_07_resolve_bank_domain_uses_word_boundaries():
    assert quiz_service._resolve_bank_domain(None, "HTML Frontend Developer") == "Full Stack Development"
    assert quiz_service._resolve_bank_domain(None, "Blockchain Protocol Engineer") == "Full Stack Development"
    assert quiz_service._resolve_bank_domain(None, "Applied AI/ML Engineer") == "AI / ML"
    assert quiz_service._resolve_bank_domain(None, "Senior Cloud DevOps") == "Cloud & DevOps"


# ---------------------------------------------------------------------------
# R2-09: Auto-finalize expired unsubmitted Round 2 attempts as Failed / 0
# ---------------------------------------------------------------------------


class _QueryR2Expire:
    def __init__(self, db, name):
        self.db = db
        self.name = name
        self._filters = {}

    def select(self, *a, **k):
        return self

    def eq(self, col, val):
        self._filters[col] = val
        return self

    def limit(self, *a, **k):
        return self

    def execute(self):
        rows = self.db.tables.get(self.name, [])
        matched = [
            r for r in rows
            if all(str(r.get(k)) == str(v) for k, v in self._filters.items())
        ]
        return SimpleNamespace(data=matched)


class _RpcCall:
    def __init__(self, db, fn, params):
        self.db = db
        self.fn = fn
        self.params = params

    def execute(self):
        self.db.rpc_calls.append((self.fn, self.params))
        if self.fn == "round2_submit_atomic":
            r2 = self.params["p_round2"]
            for row in self.db.tables["application_rounds"]:
                if row["application_id"] == self.params["p_application_id"] and row["round_number"] == 2:
                    row["round_status"] = r2["round_status"]
                    row["score"] = r2["score"]
                    row["completed_at"] = r2["completed_at"]
                    row["details"] = r2["details"]
            app_patch = self.params.get("p_application_patch") or {}
            for app in self.db.tables["applications"]:
                if app["id"] == self.params["p_application_id"]:
                    app.update(app_patch)
            self.db.tables.setdefault("application_events", []).extend(self.params.get("p_events") or [])
        return SimpleNamespace(data={"ok": True})


class _FakeDbR2Expire:
    def __init__(self):
        started = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        expired = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
        self.rpc_calls = []
        self.tables = {
            "applications": [
                {
                    "id": "app-exp",
                    "candidate_id": "cand-1",
                    "job_role_id": "role-1",
                    "decision_status": "Shortlisted",
                    "current_stage": "Technical Quiz",
                    "current_round_number": 2,
                }
            ],
            "job_roles": [{"id": "role-1", "title": "Full Stack Developer"}],
            "application_rounds": [
                {
                    "application_id": "app-exp",
                    "round_number": 2,
                    "round_status": "In Progress",
                    "started_at": started,
                    "score": None,
                    "completed_at": None,
                    "details": {
                        "package_id": "pkg-exp",
                        "generation_status": "ready",
                        "assessment_started_at": started,
                        "assessment_expires_at": expired,
                        "questions": [{"id": "q1", "type": "mcq", "points": 5, "question": "Q", "options": ["A", "B"]}],
                        "solutions": {"q1": {"correct_index": 0}},
                    },
                }
            ],
            "application_events": [],
        }

    def table(self, name):
        return _QueryR2Expire(self, name)

    def rpc(self, fn, params):
        return _RpcCall(self, fn, params)


def test_r2_09_expired_unsubmitted_attempt_auto_finalizes_failed_zero(monkeypatch):
    fake_db = _FakeDbR2Expire()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: fake_db)
    monkeypatch.setattr(quiz_service, "fetch_application", lambda _id: fake_db.tables["applications"][0])
    monkeypatch.setattr(quiz_service, "fetch_role", lambda _id: fake_db.tables["job_roles"][0])
    monkeypatch.setattr(quiz_service, "invalidate_application_list_cache", lambda: None)

    status_res = quiz_service.get_quiz_status_for_application("app-exp", {"user_id": "cand-1", "role": "candidate"})
    assert status_res["round_status"] == "Failed"
    assert status_res["is_expired"] is True
    assert status_res["is_completed"] is True

    app_row = fake_db.tables["applications"][0]
    r2_row = fake_db.tables["application_rounds"][0]
    assert app_row["decision_status"] == "Rejected"
    assert app_row["current_stage"] == "Closed"
    assert r2_row["round_status"] == "Failed"
    assert r2_row["score"] == 0.0
    assert r2_row["details"]["expired_auto_submitted"] is True
    assert any(ev["event_type"] == "round_2_expired" for ev in fake_db.tables["application_events"])

    # Late submit is still rejected with 403/400 (cannot reopen/overwrite)
    fake_db2 = _FakeDbR2Expire()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: fake_db2)
    monkeypatch.setattr(quiz_service, "fetch_application", lambda _id: fake_db2.tables["applications"][0])
    monkeypatch.setattr(quiz_service, "fetch_role", lambda _id: fake_db2.tables["job_roles"][0])
    with pytest.raises(HTTPException) as exc_info:
        quiz_service.submit_quiz_for_application("app-exp", {"user_id": "cand-1", "role": "candidate"}, {})
    assert exc_info.value.status_code == 403
    assert fake_db2.tables["applications"][0]["decision_status"] == "Rejected"
    assert fake_db2.tables["application_rounds"][0]["score"] == 0.0


# ---------------------------------------------------------------------------
# R2-10: Windows shlex parsing + expanded hard bank pool depth
# ---------------------------------------------------------------------------


def test_r2_10_windows_command_prefix_preserves_backslashes(monkeypatch):
    monkeypatch.setattr(code_runner.os, "name", "nt")
    settings = SimpleNamespace(sandbox_docker_command=r"C:\Tools\Docker\docker.exe -H unix:///var/run/docker.sock")
    parts = code_runner._command_prefix(settings)
    assert parts == [r"C:\Tools\Docker\docker.exe", "-H", "unix:///var/run/docker.sock"]


def test_r2_10_hard_mcq_fallback_pool_has_depth_for_repeat_prevention():
    for domain in ALL_DOMAINS:
        _e, _m, hard = quiz_service._raw_domain_mcq_pools(domain)
        assert len(hard) >= 6, f"{domain} only has {len(hard)} hard MCQs; need >= 6 for reconduct"
