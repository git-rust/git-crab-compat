require 'minitest/autorun'
require_relative 'observe'

class ObservationTest < Minitest::Test
  Stat = Struct.new(:uid, :dev, :ino, :kind, :mode) do
    def directory?
      kind == :dir
    end

    def file?
      kind == :file
    end
  end

  class Fixture < Observation
    attr_reader :data, :nodes, :config
    attr_accessor :response

    def initialize
      @data = {}
      @nodes = {}
      @config = {}
      @response = "HTTP/1.1 204 No Content\r\n"
    end

    def read(path)
      data.fetch(path)
    end

    def stat(path)
      nodes.fetch(path)
    end

    def realpath(path)
      return '/opt/gitlab/embedded/bin/postgres' if path == '/proc/2/exe'
      return '/opt/gitlab/embedded/bin/registry' if path == '/proc/3/exe'
      path
    end

    def callback
      response
    end
  end

  def setup
    @lab = Fixture.new
    @data = @lab.data
    @nodes = @lab.nodes
    @nodes['/proc/self/ns/net'] = Stat.new(0, 0, 42)
    @data['/proc/net/dev'] = "Inter-| Receive\n face |bytes\n   lo: 123\n"
    @data['/proc/net/tcp'] = [8080, 18450, 18770].map { |port| "  0: 0100007F:%04X 00000000:0000 0A\n" % port }.join
    @data['/proc/net/tcp6'] = ''
    @data['/sys/fs/cgroup/cpu.max'] = "300000 100000\n"
    @data['/sys/fs/cgroup/memory.max'] = "12884901888\n"
    @data['/proc/self/mountinfo'] = ''
  end

  def tmpfs(path, dev)
    @data['/proc/self/mountinfo'] << "20 10 0:1 / #{path} rw - tmpfs tmpfs rw\n"
    @nodes[path] = Stat.new(path == '/lab' ? 65534 : 0, dev, 10, :dir, 0o700)
  end

  def process(pid, uid, name)
    @data["/proc/#{pid}/status"] = "Name:\t#{name}\nUid:\t#{uid}\t#{uid}\t#{uid}\t#{uid}\n"
    @data["/proc/#{pid}/cmdline"] = "#{name}\0"
  end

  def certificate(serial)
    @signer ||= OpenSSL::PKey::EC.generate('prime256v1')
    cert = OpenSSL::X509::Certificate.new
    cert.serial = serial
    cert.subject = cert.issuer = OpenSSL::X509::Name.parse('/CN=fixture')
    cert.not_before = Time.at(0)
    cert.not_after = Time.at(3600)
    cert.public_key = @signer
    cert.sign(@signer, OpenSSL::Digest::SHA256.new)
    cert.to_pem
  end

  def registry(path, blobs, cert)
    @data["#{path}/config.yml"] = "storage:\n  filesystem:\n    rootdirectory: #{blobs}\n"
    @data["#{path}/#{cert}"] = certificate(1)
  end

  def forge
    tmpfs('/lab', 18)
    process(1, 65534, '/inputs/forge-server')
    @data['/proc/1/environ'] = "FORGE_SENDMAIL=/bin/false\0FORGE_REPOS=/lab/forge/repos\0"
    %w[postgres registry].each_with_index do |name, i|
      @data["/lab/forge/#{name}.pid"] = "#{i + 2}\n"
      process(i + 2, 65534, "/opt/gitlab/embedded/bin/#{name}")
    end
    %w[db repos registry/blobs].each { |dir| @nodes["/lab/forge/#{dir}"] = Stat.new(65534, 18, 13, :dir) }
    @nodes['/lab/forge/registry/issuer.key'] = Stat.new(65534, 18, 15, :file)
    registry('/lab/forge/registry', '/lab/forge/registry/blobs', 'issuer.crt')
  end

  def ce
    tmpfs('/var/opt/gitlab', 24)
    tmpfs('/etc/gitlab', 25)
    @lab.config['GITLAB_OMNIBUS_CONFIG'] = "gitlab_rails['gitlab_email_enabled'] = false\ngitlab_rails['smtp_enable'] = false\n"
    @data['/etc/passwd'] = "git:x:901:10\ngitlab-psql:x:902:10\nregistry:x:903:10\ngitlab-redis:x:904:10\n"
    services = { 'puma' => 901, 'gitaly' => 901, 'sidekiq' => 901, 'postgresql' => 902,
                 'registry' => 903, 'redis' => 904 }
    services.each_with_index do |(name, uid), i|
      @data["/opt/gitlab/service/#{name}/supervise/pid"] = "#{i + 10}\n"
      process(i + 10, uid, name)
    end
    { 'git-data/repositories' => 901, 'gitlab-rails/shared' => 901, 'postgresql/data' => 902,
      'gitlab-rails/shared/registry' => 903, 'redis' => 904 }.each do |dir, uid|
      @nodes["/var/opt/gitlab/#{dir}"] = Stat.new(uid, 24, 9, :dir)
    end
    @nodes['/etc/gitlab/gitlab-secrets.json'] = Stat.new(0, 25, 16, :file)
    registry('/var/opt/gitlab/registry', '/var/opt/gitlab/gitlab-rails/shared/registry', 'gitlab-registry.crt')
  end

  def test_only_aggregate_fields
    forge
    result = @lab.observe('forge')
    assert_equal %i[cpu_max key_sha256 memory_bytes netns stores uid], result.keys.sort
    assert_equal [65534, 42, 300000, 12884901888], result.values_at(:uid, :netns, :cpu_max, :memory_bytes)
    assert_equal %i[cache db git keys objects queue registry], result[:stores].keys.sort
    assert_equal [18], result[:stores].values.uniq
    assert_match(/\A[0-9a-f]{64}\z/, result[:key_sha256])
    ce
    result = @lab.observe('ce')
    assert_equal 901, result[:uid]
    assert_equal 25, result[:stores][:keys]
    assert_equal [24, 25], result[:stores].values.uniq.sort
  end

  def test_registry_flow_mappings
    ce
    @data['/var/opt/gitlab/registry/config.yml'] =
      'storage: {"filesystem":{"rootdirectory":"/var/opt/gitlab/gitlab-rails/shared/registry"}}'
    assert_equal 24, @lab.observe('ce')[:stores][:registry]
    forge
    @data['/lab/forge/registry/config.yml'] = 'storage: {filesystem: {rootdirectory: /lab/forge/registry/blobs}}'
    assert_equal 18, @lab.observe('forge')[:stores][:registry]
  end

  def test_registry_rejects_misplaced_or_invalid_root
    forge
    config = '/lab/forge/registry/config.yml'
    @data[config] = "storage:\n  other:\n    rootdirectory: /lab/forge/registry/blobs\n"
    assert_raises(RuntimeError) { @lab.observe('forge') }
    [nil, false, 1, [], {}, '', '  '].each do |value|
      @data[config] = JSON.generate(storage: { filesystem: { rootdirectory: value } })
      assert_raises(RuntimeError) { @lab.registry('/lab/forge/registry') }
    end
  end

  def test_certificate_renewal_does_not_change_key_identity
    forge
    fingerprint = @lab.observe('forge')[:key_sha256]
    path = '/lab/forge/registry/issuer.crt'
    @data[path] = certificate(2)
    assert_equal fingerprint, @lab.observe('forge')[:key_sha256]
    @data[path] = "-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n"
    assert_raises(OpenSSL::X509::CertificateError) { @lab.observe('forge') }
  end

  def test_private_forge_mount
    forge
    @nodes['/lab'].mode = 0o755
    assert_raises(RuntimeError) { @lab.observe('forge') }
    @nodes['/lab'].mode = 0o700
    @nodes['/lab'].uid = 0
    assert_raises(RuntimeError) { @lab.observe('forge') }
  end

  def test_wildcard_callback_alongside_loopback
    ce
    @data['/proc/net/tcp6'] = "  0: #{'0' * 32}:%04X 00000000:0000 0A\n" % 18770
    assert_raises(RuntimeError) { @lab.observe('ce') }
  end

  def test_forge_rejects_mail_or_wrong_process
    forge
    @data['/proc/1/environ'].sub!('/bin/false', '/usr/sbin/sendmail')
    assert_raises(RuntimeError) { @lab.observe('forge') }
    forge
    process(1, 0, '/inputs/forge-server')
    assert_raises(RuntimeError) { @lab.observe('forge') }
  end

  def test_restartable_forge_checks_the_child_before_first_write
    forge
    expected = @lab.observe('forge')
    process(1, 65534, '/bin/bash')
    @data['/lab/forge/server.pid'] = "42\n"
    process(42, 65534, '/inputs/forge-server')
    @data['/proc/42/status'] << "PPid:\t1\n"
    @data['/proc/42/environ'] = @data.delete('/proc/1/environ')
    assert_raises(RuntimeError) { @lab.observe('forge') }
    assert_equal expected, @lab.observe('forge-restartable')
    { '/proc/42/status' => ["PPid:\t11\nUid:\t65534\t65534\t65534\t65534\n",
                            "PPid:\t1\nUid:\t0\t0\t0\t0\n"],
      '/proc/42/environ' => ['FORGE_SENDMAIL=/bin/false', 'FORGE_REPOS=/lab/forge/repos'],
      '/proc/42/cmdline' => ['/bin/bash'],
      '/lab/forge/server.pid' => ['1', '-1', '42/../1'] }.each do |path, values|
      original = @data.fetch(path)
      values.each do |value|
        @data[path] = value
        assert_raises(RuntimeError) { @lab.observe('forge-restartable') }
      end
      @data[path] = original
    end
    @nodes['/lab/forge/repos'].uid = 0
    assert_raises(RuntimeError) { @lab.observe('forge-restartable') }
  end

  def test_ce_rejects_mail_or_another_service_owner
    ce
    @lab.config['GITLAB_OMNIBUS_CONFIG'].sub!('false', 'true')
    assert_raises(RuntimeError) { @lab.observe('ce') }
    ce
    process(10, 0, 'puma')
    assert_raises(RuntimeError) { @lab.observe('ce') }
  end

  def test_storage_and_mounts
    ce
    @nodes['/var/opt/gitlab/git-data/repositories'].uid = 0
    assert_raises(RuntimeError) { @lab.observe('ce') }
    forge
    @nodes['/lab/forge/registry/blobs'].dev = 19
    assert_raises(RuntimeError) { @lab.observe('forge') }
    @nodes['/lab/forge/registry/blobs'].dev = 18
    @data['/proc/self/mountinfo'] = ''
    assert_raises(RuntimeError) { @lab.observe('forge') }
  end

  def test_rejects_nonlocal_or_inactive_listeners
    forge
    @lab.response = "HTTP/1.1 200 OK\r\n"
    assert_raises(RuntimeError) { @lab.observe('forge') }
    @lab.response = "HTTP/1.1 204 No Content\r\n"
    @data['/proc/net/tcp'].sub!('0100007F:4952', '00000000:4952')
    assert_raises(RuntimeError) { @lab.observe('forge') }
    @data['/proc/net/tcp'].sub!('00000000:4952', '0100007F:4952')
    @data['/proc/net/dev'] << " eth0: 1\n"
    assert_raises(RuntimeError) { @lab.observe('forge') }
  end

  def test_cgroup_limits
    forge
    @data['/sys/fs/cgroup/cpu.max'] = '300000 200000'
    assert_raises(RuntimeError) { @lab.observe('forge') }
    @data['/sys/fs/cgroup/cpu.max'] = '300000 100000'
    @data['/sys/fs/cgroup/memory.max'] = 'max'
    assert_raises(RuntimeError) { @lab.observe('forge') }
  end
end
