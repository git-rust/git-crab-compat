require 'digest'
require 'json'
require 'openssl'
require 'socket'
require 'timeout'
require 'yaml'

class Observation
  attr_reader :stage

  def initialize
    @config = ENV
  end

  def read(path)
    File.binread(path)
  end

  def stat(path)
    File.stat(path)
  end

  def realpath(path)
    File.realpath(path)
  end

  def callback
    Timeout.timeout(2) do
      TCPSocket.open('127.0.0.1', 18770) do |socket|
        socket.write("GET / HTTP/1.1\r\nHost: 127.0.0.1:18770\r\nConnection: close\r\n\r\n")
        socket.gets(256)
      end
    end
  end

  def network(port)
    @stage = :network
    raise unless read('/proc/net/dev').lines.drop(2).map { |line| line.split(':').first.strip } == ['lo']
    ns = stat('/proc/self/ns/net').ino
    raise unless ns.positive?
    listeners = %w[tcp tcp6].flat_map do |table|
      read("/proc/net/#{table}").lines.map(&:split).select { |row| row[3] == '0A' }.map { |row| row[1] }
    end
    [port, 18770].each do |number|
      suffix = ':%04X' % number
      raise unless listeners.select { |address| address.end_with?(suffix) } == ["0100007F#{suffix}"]
    end
    @stage = :callback
    raise unless /\AHTTP\/1\.[01] 204(?: |\r\n)/.match?(callback)
    ns
  end

  def process(pid, uid)
    raise unless /\A[1-9]\d*\z/.match?(pid)
    ids = read("/proc/#{pid}/status").lines.find { |line| line.start_with?('Uid:') }
    raise unless ids && ids.split.drop(1) == [uid.to_s] * 4
  end

  def mount(root)
    mounts = read('/proc/self/mountinfo').lines.select { |line| line.split[4] == root }
    raise unless mounts.size == 1 && mounts.first.include?(' - tmpfs ')
    info = stat(root)
    raise unless info.directory? && info.dev.positive?
    if root == '/lab'
      raise unless info.uid == 65534 && (info.mode & 0o7777) == 0o700
    end
    info.dev
  end

  def store(path, uid, dev, file = false)
    info = stat(path)
    raise unless realpath(path) == path && info.dev == dev && info.uid == uid
    raise unless file ? info.file? : info.directory?
    info.dev
  end

  def registry(path)
    root = YAML.safe_load(read("#{path}/config.yml")).dig('storage', 'filesystem', 'rootdirectory')
    raise unless root.is_a?(String) && !root.strip.empty?
    root
  end

  def ce
    @stage = :processes
    users = read('/etc/passwd').lines.to_h do |line|
      name, _, uid = line.split(':')
      [name, Integer(uid, 10)]
    end
    git, pg, redis, reg = users.fetch_values('git', 'gitlab-psql', 'gitlab-redis', 'registry')
    { puma: git, gitaly: git, sidekiq: git, postgresql: pg, redis: redis, registry: reg }.each do |name, uid|
      raise unless uid.positive?
      process(read("/opt/gitlab/service/#{name}/supervise/pid").strip, uid)
    end
    @stage = :mail
    config = @config.fetch('GITLAB_OMNIBUS_CONFIG').lines.map(&:strip)
    %w[gitlab_email_enabled smtp_enable].each do |key|
      setting = "gitlab_rails['#{key}']"
      raise unless config.select { |line| line.start_with?(setting) } == ["#{setting} = false"]
    end
    @stage = :storage
    root = '/var/opt/gitlab'
    dev = mount(root)
    keys = mount('/etc/gitlab')
    raise if keys == dev
    blobs = registry("#{root}/registry")
    raise unless blobs == "#{root}/gitlab-rails/shared/registry"
    queue = store("#{root}/redis", redis, dev)
    stores = { db: store("#{root}/postgresql/data", pg, dev),
               git: store("#{root}/git-data/repositories", git, dev),
               registry: store(blobs, reg, dev),
               keys: store('/etc/gitlab/gitlab-secrets.json', 0, keys, true),
               objects: store("#{root}/gitlab-rails/shared", git, dev),
               queue: queue, cache: queue }
    [git, stores, "#{root}/registry/gitlab-registry.crt"]
  end

  def forge(restartable)
    @stage = :processes
    root = '/lab/forge'
    uid = 65534
    process('1', uid)
    server = '1'
    if restartable
      server = read("#{root}/server.pid").strip
      raise if server == '1'
      process(server, uid)
      raise unless read("/proc/#{server}/status").lines.any? { |line| line.split == %w[PPid: 1] }
    end
    raise unless read("/proc/#{server}/cmdline").split("\0").first == '/inputs/forge-server'
    %w[postgres registry].each do |name|
      pid = read("#{root}/#{name}.pid").strip
      process(pid, uid)
      raise unless realpath("/proc/#{pid}/exe") == realpath("/opt/gitlab/embedded/bin/#{name}")
    end
    @stage = :mail
    env = read("/proc/#{server}/environ").split("\0")
    raise unless env.include?('FORGE_SENDMAIL=/bin/false')
    @stage = :storage
    dev = mount('/lab')
    raise unless env.include?("FORGE_REPOS=#{root}/repos") && registry("#{root}/registry") == "#{root}/registry/blobs"
    db = store("#{root}/db", uid, dev)
    repos = store("#{root}/repos", uid, dev)
    stores = { db: db, git: repos, registry: store("#{root}/registry/blobs", uid, dev),
               keys: store("#{root}/registry/issuer.key", uid, dev, true),
               objects: repos, queue: db, cache: db }
    [uid, stores, "#{root}/registry/issuer.crt"]
  end

  def observe(side)
    @stage = :inputs
    raise unless %w[ce forge forge-restartable].include?(side)
    @stage = :limits
    cpu = read('/sys/fs/cgroup/cpu.max').split
    memory = read('/sys/fs/cgroup/memory.max').strip
    raise unless cpu == %w[300000 100000] && memory == '12884901888'
    ns = network(side == 'ce' ? 8080 : 18450)
    uid, stores, path = side == 'ce' ? ce : forge(side == 'forge-restartable')
    @stage = :key
    certificate = OpenSSL::X509::Certificate.new(read(path))
    { uid: uid, netns: ns, cpu_max: cpu.first.to_i, memory_bytes: memory.to_i,
      stores: stores, key_sha256: Digest::SHA256.hexdigest(certificate.public_key.to_der) }
  end
end

if $PROGRAM_NAME == __FILE__
  observer = Observation.new
  begin
    result = observer.observe(ARGV.length == 1 ? ARGV.first : nil)
    puts JSON.generate(result)
  rescue StandardError
    warn "observe_#{observer.stage}"
    exit 2
  end
end
