require 'base64'
require 'digest'
require 'tmpdir'
require_relative 'project_accounts'

module RestSeed
  # The same empty tree, message and identities as rest_local.seed and git_ops._environment.
  COMMIT = '8435a507ac234293fcf1488a4c75543444bb79c6'.freeze
  PROJECT = 'swap-lab/sample'.freeze

  module_function

  def git_path
    bin = '/opt/gitlab/embedded/bin'
    versions = Dir.glob("#{bin}/gitaly-git*").select { |p| p.match?(%r{/gitaly-git(-v?[0-9.]+)?\z}) }
    candidates = ["#{bin}/git", *versions, *Dir.glob('/opt/gitlab/embedded/libexec/gitaly/git*/git')]
    candidates.find { |path| File.file?(path) && File.executable?(path) } || raise('missing embedded Git')
  end

  def git(root, *args, auth: {}, binary: git_path)
    env = { 'PATH' => '/opt/gitlab/embedded/bin:/usr/bin:/bin', 'HOME' => root, 'LC_ALL' => 'C',
            'GIT_CONFIG_NOSYSTEM' => '1', 'GIT_CONFIG_GLOBAL' => '/dev/null', 'GIT_TERMINAL_PROMPT' => '0',
            'GIT_ALLOW_PROTOCOL' => 'http', 'GIT_CEILING_DIRECTORIES' => File.dirname(root) }
    %w[AUTHOR COMMITTER].each do |role|
      env["GIT_#{role}_NAME"] = 'Swap owner'
      env["GIT_#{role}_EMAIL"] = 'swapowner@example.invalid'
      env["GIT_#{role}_DATE"] = '2024-01-01T00:00:00Z'
    end
    out, _, status = Open3.capture3(env.merge(auth), binary, '-c', 'http.followRedirects=false',
                                    *args, chdir: root, unsetenv_others: true)
    return yield(out, status.exitstatus) if block_given?

    raise 'fixture Git failed' unless status.success?
    out
  end

  def auth(username, token)
    value = Base64.strict_encode64("#{username}:#{token}")
    { 'GIT_CONFIG_COUNT' => '1', 'GIT_CONFIG_KEY_0' => 'http.extraHeader',
      'GIT_CONFIG_VALUE_0' => "Authorization: Basic #{value}" }
  end

  def remote(side)
    "http://127.0.0.1:#{ProjectAccounts::PORTS.fetch(side)}/#{PROJECT}.git"
  end

  def refs(side, username, token)
    Dir.mktmpdir do |root|
      git(root, 'ls-remote', '--symref', remote(side), auth: auth(username, token))
    end
  end

  def git_probe(side, operation, username, token)
    Dir.mktmpdir do |root|
      binary = git_path
      line = git(root, '--version', binary: binary).chomp
      version = line[/\Agit version (\d+\.\d+\.\d+(?:[.-][0-9A-Za-z]+)*)\z/, 1]
      raise unless version && version.bytesize <= 64
      tool = { version: version, sha256: Digest::SHA256.file(binary).hexdigest }
      args = case operation
             when 'tool' then return tool
             when 'refs' then ['ls-remote', '--symref', remote(side)]
             when 'clone' then ['clone', '--no-checkout', '--no-local', remote(side), 'copy']
             else raise
             end
      git(root, *args, auth: auth(username, token), binary: binary) do |out, code|
        raise unless code.is_a?(Integer) && code.between?(0, 255)
        facts = { tool: tool, exit: code, branch: nil, origin_head: nil, head: nil,
                  main: nil, zulu: nil, ref_count: 0, tree: nil }
        next facts unless code.zero?

        if operation == 'refs'
          read_refs(out, 'refs/heads/', facts)
        else
          read_clone(root, binary, facts)
        end
        facts
      end
    end
  end

  def read_refs(output, prefix, facts)
    refs = {}
    output.b.each_line(chomp: true) do |line|
      value, ref = line.split("\t", 2)
      if ref == 'HEAD' && value.start_with?('ref: ')
        raise if facts[:branch]
        facts[:branch] = value == 'ref: refs/heads/main' ? 'main' : 'other'
      else
        raise unless value.match?(/\A[0-9a-f]{40}\z/) && ref && !refs.key?(ref)
        refs[ref] = value
      end
    end
    facts[:head] = refs.delete('HEAD')
    refs.delete('refs/remotes/origin/HEAD') if prefix == 'refs/remotes/origin/'
    facts[:main], facts[:zulu] = refs.values_at("#{prefix}main", "#{prefix}zulu")
    facts[:ref_count] = refs.size
  end

  def read_clone(root, binary, facts)
    read = ->(*args, &block) { git(root, '-C', 'copy', *args, binary: binary, &block) }
    read.call('fsck', '--full', '--no-dangling')
    pointers = { branch: %w[HEAD refs/heads/main],
                 origin_head: %w[refs/remotes/origin/HEAD refs/remotes/origin/main] }
    pointers.each do |key, (ref, main)|
      read.call('symbolic-ref', '--quiet', '--no-recurse', ref) do |out, code|
        raise unless [0, 1].include?(code)
        facts[key] = out.chomp == main ? 'main' : 'other' if code.zero?
      end
    end
    refs = read.call('for-each-ref', '--format=%(objectname)%09%(refname)', 'refs/remotes/origin', 'refs/tags')
    read_refs(refs, 'refs/remotes/origin/', facts)
    read.call('rev-parse', '--verify', '--quiet', 'HEAD^{commit}') do |out, code|
      next if code == 1
      raise unless code == 0 && out.chomp.match?(/\A[0-9a-f]{40}\z/)
      facts[:head] = out.chomp
      commit = read.call('cat-file', 'commit', facts[:head])
      facts[:tree] = commit.b[/\Atree ([0-9a-f]{40})\n/, 1] || raise
    end
  end

  def push(side, username, token)
    Dir.mktmpdir do |root|
      git(root, 'init', '--template=', '--initial-branch=main')
      git(root, 'commit', '--allow-empty', '-m', 'T02 branch fixture [skip ci]')
      git(root, 'branch', 'zulu')
      raise 'unexpected root commit' unless git(root, 'rev-parse', 'HEAD').strip == COMMIT
      yield 'seed-push' if block_given?
      git(root, 'push', '--atomic', remote(side), 'main', 'zulu', auth: auth(username, token))
    end
    yield 'seed-refs' if block_given?
    expected = ["ref: refs/heads/main\tHEAD", "#{COMMIT}\tHEAD", "#{COMMIT}\trefs/heads/main", "#{COMMIT}\trefs/heads/zulu"]
    raise 'unexpected refs' unless refs(side, username, token).lines(chomp: true).sort == expected.sort
  end

  def configure_ce(pid)
    script = <<~RUBY_SCRIPT
      project = Project.find(#{pid})
      abort unless Project.count == 1 && project.full_path == 'swap-lab/sample' && project.private?
      abort if Gitlab::Tracking::EventEligibilityChecker.send_frontend_events?
      Feature.disable(:use_new_branches_finder_api)
      Feature.disable(:branch_list_keyset_pagination)
      Feature.enable(:only_positive_pagination_values)
      abort unless Feature.enabled?(:use_new_branches_finder_api, project) == false
      abort unless Feature.enabled?(:branch_list_keyset_pagination, project) == false
      abort unless Feature.enabled?(:only_positive_pagination_values, project) == true
    RUBY_SCRIPT
    _, _, status = Open3.capture3('/opt/gitlab/bin/gitlab-rails', 'runner', '-', stdin_data: script)
    raise 'CE fixture flags' unless status.success?
  end

  def request(side, token, path, body = nil)
    status, data = ProjectAccounts.request(side, token, body ? 'POST' : 'GET', path, body)
    raise 'unexpected fixture response' unless status == (body ? 201 : 200)
    data
  end

  def id(row)
    value = row.fetch('id')
    raise 'invalid id' unless value.is_a?(Integer) && value.positive?
    value
  end

  def user_names(owner, absent)
    raise 'invalid fixture owner' unless owner.is_a?(String) && owner.match?(/\Aiid[0-9a-f]{12}owner\z/)
    raise 'invalid absent name' unless absent.is_a?(String) && absent.match?(/\A[0-9a-f]{20}\z/)
    { 'owner' => owner, 'absent' => absent }
  end

  def create(side, &progress)
    yield 'seed-accounts' if block_given?
    accounts = ProjectAccounts.create(side)
    tokens = { 'owner' => accounts.fetch('owner'), 'reporter' => accounts.fetch('reporter'),
               'outsider' => accounts.fetch('developer') }
    yield 'seed-actors' if block_given?
    actors = tokens.transform_values { |token| request(side, token, '/user') }
    ids = actors.transform_values { |actor| id(actor) }
    raise 'duplicate actor' unless ids.values.uniq.size == 3
    names = user_names(actors.fetch('owner').fetch('username'), SecureRandom.hex(10))
    raise 'existing fixture name' if actors.values.any? { |actor| actor['username'] == names['absent'] }
    owner = tokens.fetch('owner')
    yield 'seed-empty' if block_given?
    %w[/groups /projects].each { |path| raise 'nonempty fixture' unless request(side, owner, path) == [] }
    yield 'seed-group' if block_given?
    group = request(side, owner, '/groups', 'name' => 'swap-lab', 'path' => 'swap-lab', 'visibility' => 'private')
    raise 'unexpected group' unless group.values_at('path', 'visibility') == %w[swap-lab private]
    yield 'seed-project' if block_given?
    project = request(side, owner, '/projects', 'namespace_id' => id(group), 'name' => 'sample',
                      'path' => 'sample', 'visibility' => 'private', 'default_branch' => 'main',
                      'repository_access_level' => 'enabled', 'merge_requests_access_level' => 'enabled',
                      'initialize_with_readme' => false, 'auto_devops_enabled' => false, 'builds_access_level' => 'disabled')
    pid = id(project)
    raise 'unexpected project' unless project.values_at('path_with_namespace', 'visibility') == [PROJECT, 'private']
    yield 'seed-grant' if block_given?
    members = "/projects/#{pid}/members"
    request(side, owner, members, 'user_id' => ids['reporter'], 'access_level' => 20)
    levels = request(side, owner, "#{members}/all").to_h { |row| [id(row), row.fetch('access_level')] }
    raise 'unexpected access' unless levels[ids['reporter']] == 20 && !levels.key?(ids['outsider'])
    if side == 'ce'
      yield 'seed-flags' if block_given?
      configure_ce(pid)
    end
    yield 'seed-git' if block_given?
    push(side, names.fetch('owner'), owner, &progress)
    yield 'seed-ci' if block_given?
    status, updated = ProjectAccounts.request(side, owner, 'PUT', "/projects/#{pid}", 'builds_access_level' => 'enabled')
    raise 'CI enable failed' unless status == 200 && id(updated) == pid && updated['builds_access_level'] == 'enabled'
    { 'tokens' => tokens, 'ids' => ids, 'names' => names, 'project' => pid, 'commit' => COMMIT }
  end
end
