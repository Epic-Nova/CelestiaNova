//! Sample outside the HTTP path. A missing Linux/cgroup counter never makes
//! a gateway unavailable. In-flight worker and admission counts still apply.
use std::fs;
use std::time::Instant;

fn ratio(used: u64, total: u64) -> usize {
    used.saturating_mul(100)
        .checked_div(total)
        .unwrap_or(0)
        .min(100) as usize
}
fn number(text: &str, name: &str) -> Option<u64> {
    text.lines().find_map(|line| {
        let mut words = line.split_whitespace();
        (words.next()? == name)
            .then(|| words.next()?.parse().ok())
            .flatten()
    })
}
fn read(path: &str) -> String {
    fs::read_to_string(path).unwrap_or_default()
}
#[derive(Default)]
pub(crate) struct Sample {
    cpu: Option<(u64, u64)>,
    quota: Option<(Instant, u64)>,
}
impl Sample {
    pub fn update(mut self) -> (Self, usize) {
        let mut percent = 0;
        let cpu = read("/proc/stat");
        if let Some(fields) = cpu.lines().next() {
            let ticks: Vec<u64> = fields
                .split_whitespace()
                .skip(1)
                .take(8)
                .filter_map(|s| s.parse().ok())
                .collect();
            if ticks.len() == 8 {
                let total = ticks.iter().sum::<u64>();
                let idle = ticks[3] + ticks[4];
                if let Some((previous, rest)) = self.cpu.replace((total, idle)) {
                    let elapsed = total.saturating_sub(previous);
                    percent = ratio(elapsed.saturating_sub(idle.saturating_sub(rest)), elapsed);
                }
            }
        }
        let ram = read("/proc/meminfo");
        if let (Some(total), Some(free)) =
            (number(&ram, "MemTotal:"), number(&ram, "MemAvailable:"))
        {
            percent = percent.max(ratio(total.saturating_sub(free), total));
        }
        let limit = read("/sys/fs/cgroup/cpu.max");
        let mut fields = limit.split_whitespace().map(|s| s.parse::<u64>().ok());
        if let (Some(cores), Some(period), Some(used)) = (
            fields.next().flatten(),
            fields.next().flatten(),
            number(&read("/sys/fs/cgroup/cpu.stat"), "usage_usec"),
        ) {
            let now = Instant::now();
            if let Some((then, previous)) = self.quota.replace((now, used)) {
                let elapsed = now.duration_since(then).as_micros() as u64;
                percent = percent.max(ratio(
                    used.saturating_sub(previous).saturating_mul(period),
                    elapsed.saturating_mul(cores),
                ));
            }
        }
        if let (Ok(used), Ok(total)) = (
            read("/sys/fs/cgroup/memory.current").trim().parse::<u64>(),
            read("/sys/fs/cgroup/memory.max").trim().parse::<u64>(),
        ) {
            let cached = number(&read("/sys/fs/cgroup/memory.stat"), "inactive_file").unwrap_or(0);
            percent = percent.max(ratio(used.saturating_sub(cached), total));
        }
        (self, percent)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_utilization() {
        assert_eq!(
            number("MemTotal: 60 kB\nMemAvailable: 32 kB", "MemAvailable:"),
            Some(32)
        );
        assert_eq!(ratio(1, 0), 0);
        assert_eq!(ratio(99, 32), 100);
        assert_eq!(ratio(2, 8), 25);
    }
}
