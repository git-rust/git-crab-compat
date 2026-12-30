require 'date'
require 'json'
require 'net/http'
require 'open3'
require 'securerandom'

module ProjectAccounts
  PORTS = { 'ce' => 8080, 'forge' => 18450 }.freeze
  CE_OPERATOR = <<~'RUBY_SCRIPT'
    root = User.find_by_username!('root')
    abort unless root.admin? && root.active? && !Project.exists?
    abort if User.where(user_type: [0, nil]).where.not(id: root.id).exists?
    pat = root.personal_access_tokens.create!(name: 'Disposable project setup',
      scopes: [:api], expires_at: Date.current + 2.days)
    puts pat.token
  RUBY_SCRIPT

  module_function

  def request(side, token, method, path, body = nil)
    raise 'invalid request' unless %w[GET POST PUT PATCH DELETE].include?(method) && path.match?(%r{\A/[a-z][^\s]*\z})
    http = Net::HTTP.new('127.0.0.1', PORTS.fetch(side), nil)
    req = Net::HTTPGenericRequest.new(method, !body.nil?, true, "/api/v4#{path}")
    req['Private-Token'] = token
    if body
      req['Content-Type'] = 'application/json'
      req.body = JSON.generate(body)
    end
    response = http.request(req)
    [response.code.to_i, response.body.to_s.empty? ? nil : JSON.parse(response.body)]
  rescue JSON::ParserError
    raise 'invalid API response', cause: nil
  end

  def credential(*args, **options)
    output, _, status = Open3.capture3(*args, **options)
    raise 'account provisioning failed' unless status.success? && output.chomp.match?(/\A\S+\z/)
    output.chomp
  end

  def ce_user(operator, name)
    status, user = request('ce', operator, 'POST', '/users',
                           username: name, name: name, email: "#{name}@example.invalid",
                           password: SecureRandom.hex(24), skip_confirmation: true,
                           projects_limit: 20, can_create_group: true)
    raise 'unexpected account' unless status == 201 && user.is_a?(Hash) && user['username'] == name
    id = user['id']
    raise 'invalid new user id' unless id.is_a?(Integer) && id.positive?
    status, pat = request('ce', operator, 'POST', "/users/#{id}/personal_access_tokens",
                          name: 'Disposable project access', scopes: ['api'], expires_at: (Time.now.utc.to_date + 2).iso8601)
    raise 'token creation failed' unless status == 201 && pat.is_a?(Hash)
    [pat['token'], id]
  end

  def create(side)
    case side
    when 'ce'
      operator = credential('/opt/gitlab/bin/gitlab-rails', 'runner', '-', stdin_data: CE_OPERATOR)
    when 'forge'
      password = File.binread('/lab/forge/password').chomp
      raise 'invalid lab' unless password.match?(/\A[0-9a-f]{48}\z/)
      env = { 'DATABASE_URL' => "postgres://bench:#{password}@127.0.0.1:18452/postgres?sslmode=disable" }
    else
      raise 'unknown side'
    end

    prefix = "iid#{SecureRandom.hex(6)}"
    ids = []
    tokens = {}
    %w[owner reporter developer].each do |role|
      name = prefix + role
      token, expected = if operator
                          ce_user(operator, name)
                        else
                          credential(env, '/inputs/forge-server', 'create-user', name)
                        end
      raise 'invalid token' unless token.is_a?(String) && token.match?(/\A\S+\z/) && token != operator && !tokens.value?(token)
      status, user = request(side, token, 'GET', '/user')
      raise 'wrong identity' unless status == 200 && user.is_a?(Hash) && user['username'] == name
      raise 'unexpected account state' unless user['state'] == 'active' && user.fetch('is_admin', false) == false
      raise 'group creation disabled' if role == 'owner' && user['can_create_group'] != true
      id = user['id']
      raise 'wrong user id' unless id.is_a?(Integer) && id.positive? && !ids.include?(id) && (!operator || id == expected)
      raise 'unconfirmed CE user' if operator && user['confirmed_at'].to_s.empty?
      ids << id
      tokens[role] = token
    end
    tokens
  ensure
    if operator
      status, = request('ce', operator, 'DELETE', '/personal_access_tokens/self')
      raise 'operator cleanup failed' unless status == 204
    end
  end
end
